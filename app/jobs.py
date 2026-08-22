"""Synthesis job queue (single worker thread) and SQLite-backed library."""

import json
import logging
import queue
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import textproc, tts

log = logging.getLogger("tts-web")

DB_PATH = tts.DATA_DIR / "library.db"
PARTS_DIR = tts.AUDIO_DIR / "parts"

# Half a second of silence stitched between chunks for natural pacing.
GAP_SECS = 0.5
_GAP = np.zeros(int(GAP_SECS * tts.SAMPLE_RATE), dtype=np.float32)


@dataclass
class Job:
    id: str
    title: str
    text: str
    voice: str
    speed: float
    status: str = "queued"  # queued | running | done | error
    progress: float = 0.0
    error: str | None = None
    duration: float = 0.0
    created_at: float = field(default_factory=time.time)
    # Streaming: parts 0..parts_ready-1 are encoded and playable in order.
    parts_total: int = 0
    parts_ready: int = 0
    # Chunk texts, kept while the job is in memory for the live transcript.
    chunks: list[str] = field(default_factory=list)


class JobManager:
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._queue: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self._engine: tts.Engine | None = None
        self._init_db()
        # Part files only matter while their job is streamable in this process.
        shutil.rmtree(PARTS_DIR, ignore_errors=True)
        self._recover_jobs()
        threading.Thread(target=self._worker, daemon=True).start()

    # -- engine ------------------------------------------------------------

    def start_engine(self):
        """Load models (downloading on first run). Called at startup."""
        self._engine = tts.Engine()
        log.info("kokoro engine ready")

    @property
    def ready(self) -> bool:
        return self._engine is not None

    def voices(self) -> list[dict]:
        return self._engine.voices() if self._engine else []

    # -- jobs --------------------------------------------------------------

    def submit(self, text: str, title: str | None, voice: str, speed: float) -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            title=(title or "").strip() or textproc.default_title(text),
            text=text,
            voice=voice,
            speed=speed,
        )
        with self._lock:
            self._jobs[job.id] = job
        # Persist before enqueueing: a restart mid-job re-queues from this row.
        with self._db() as db:
            db.execute(
                "INSERT INTO jobs (id, title, text, voice, speed, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (job.id, job.title, job.text, job.voice, job.speed,
                 job.status, job.created_at),
            )
        self._queue.put(job.id)
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def job_state(self, job_id: str) -> dict | None:
        """Pollable job state; falls back to the persisted record so clients
        polling across a restart/deploy get an answer instead of a 404."""
        job = self._jobs.get(job_id)
        if job is not None:
            return {
                "id": job.id, "title": job.title, "status": job.status,
                "progress": round(job.progress, 3),
                "duration": round(job.duration, 1),
                "parts_total": job.parts_total, "parts_ready": job.parts_ready,
                "error": job.error,
            }
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        done = row["status"] == "done"
        return {
            "id": row["id"], "title": row["title"], "status": row["status"],
            "progress": 1.0 if done else 0.0,
            "duration": round(row["duration"], 1),
            "parts_total": 0, "parts_ready": 0,
            "error": row["error"],
        }

    def _recover_jobs(self):
        """Re-queue jobs a restart interrupted; prune old finished records."""
        with self._db() as db:
            db.execute(
                "DELETE FROM jobs WHERE status IN ('done', 'error') "
                "AND created_at < ?", (time.time() - 7 * 86400,))
            rows = db.execute(
                "SELECT * FROM jobs WHERE status IN ('queued', 'running') "
                "ORDER BY created_at").fetchall()
        for r in rows:
            job = Job(id=r["id"], title=r["title"], text=r["text"],
                      voice=r["voice"], speed=r["speed"],
                      created_at=r["created_at"])
            self._jobs[job.id] = job
            self._queue.put(job.id)
        if rows:
            log.info("re-queued %d job(s) interrupted by restart", len(rows))

    def _persist_status(self, job: Job):
        # The text is only needed to re-queue after a restart; drop it once
        # the job reaches a terminal state so the DB doesn't grow unbounded.
        with self._db() as db:
            db.execute(
                "UPDATE jobs SET status = ?, error = ?, duration = ?, "
                "text = CASE WHEN ? IN ('done', 'error') THEN '' ELSE text END "
                "WHERE id = ?",
                (job.status, job.error, job.duration, job.status, job.id),
            )

    def _worker(self):
        while True:
            job_id = self._queue.get()
            job = self._jobs.get(job_id)
            if job is None:
                continue
            try:
                self._run(job)
            except Exception as exc:  # noqa: BLE001 - surface any failure on the job
                log.exception("job %s failed", job.id)
                job.status = "error"
                job.error = str(exc)
                self._persist_status(job)

    def _run(self, job: Job):
        while self._engine is None:
            time.sleep(0.5)
        job.status = "running"
        self._persist_status(job)
        started = time.time()
        chunks = textproc.chunk_text(job.text) or [" "]
        job.chunks = chunks
        job.parts_total = len(chunks)
        parts_dir = self._parts_dir(job.id)
        parts_dir.mkdir(parents=True, exist_ok=True)

        durations = [0.0] * len(chunks)
        finished = [False] * len(chunks)
        publish_lock = threading.Lock()

        def synth_part(i: int, chunk: str):
            samples = self._engine.synthesize(chunk, job.voice, job.speed)
            if i < len(chunks) - 1:
                samples = np.concatenate([samples, _GAP])
            tts.encode_mp3(samples, self._part_path(job.id, i))
            # Duration of the *encoded* part: LAME pads to MP3 frame
            # boundaries, and only encoded durations sum exactly to the
            # concatenated file — raw sample counts drift ~15s over an hour.
            encoded = tts.mp3_duration(self._part_path(job.id, i))
            with publish_lock:
                durations[i] = encoded
                finished[i] = True
                job.progress = sum(finished) / len(chunks)
                # Parts become playable strictly in order: advance the ready
                # counter over the contiguous finished prefix.
                ready = job.parts_ready
                while ready < len(chunks) and finished[ready]:
                    ready += 1
                job.duration = sum(durations[:ready])
                job.parts_ready = ready

        with ThreadPoolExecutor(max_workers=tts.SYNTH_WORKERS) as pool:
            futures = [pool.submit(synth_part, i, c) for i, c in enumerate(chunks)]
        for f in futures:
            f.result()  # surface the first synthesis error, if any

        tts.concat_mp3(
            [self._part_path(job.id, i) for i in range(len(chunks))],
            self._audio_path(job.id))
        job.duration = sum(durations)
        try:
            self._write_timeline(job, durations)
        except Exception:  # noqa: BLE001 - the audio is still worth saving
            log.exception("job %s: timeline write failed", job.id)
        self._save_to_library(job)
        job.status = "done"
        self._persist_status(job)
        elapsed = time.time() - started
        log.info("job %s: %.0fs audio in %.0fs (%.1fx realtime, %d parts)",
                 job.id, job.duration, elapsed,
                 job.duration / max(elapsed, 0.01), len(chunks))

    def _write_timeline(self, job: Job, durations: list[float]):
        """Sidecar JSON mapping text to time in the concatenated file.

        Chunk starts are exact (cumulative encoded part durations). Sentence
        cues inside a chunk are char-weight interpolated over the chunk's
        speech portion (its duration minus the stitched silence gap), so cue
        error is bounded and re-anchored at every chunk boundary.
        """
        starts, t = [], 0.0
        for d in durations:
            starts.append(t)
            t += d
        cues = []
        for i, chunk in enumerate(job.chunks):
            sentences = textproc.split_sentences(chunk) or [chunk]
            gap = GAP_SECS if i < len(job.chunks) - 1 else 0.0
            speech = max(durations[i] - gap, 0.0)
            total_chars = sum(len(s) for s in sentences) or 1
            offset = 0.0
            for s in sentences:
                share = speech * len(s) / total_chars
                cues.append({"start": round(starts[i] + offset, 3),
                             "duration": round(share, 3), "text": s, "chunk": i})
                offset += share
        self._timeline_path(job.id).write_text(json.dumps({
            "version": 1,
            "duration": round(sum(durations), 3),
            "chunks": [{"start": round(s, 3), "duration": round(d, 3)}
                       for s, d in zip(starts, durations)],
            "cues": cues,
        }))

    @staticmethod
    def _audio_path(item_id: str) -> Path:
        return tts.AUDIO_DIR / f"{item_id}.mp3"

    @staticmethod
    def _timeline_path(item_id: str) -> Path:
        return tts.AUDIO_DIR / f"{item_id}.timeline.json"

    @staticmethod
    def _parts_dir(item_id: str) -> Path:
        return PARTS_DIR / item_id

    @classmethod
    def _part_path(cls, item_id: str, index: int) -> Path:
        return cls._parts_dir(item_id) / f"{index:05d}.mp3"

    def part_path(self, job_id: str, index: int) -> Path | None:
        job = self._jobs.get(job_id)
        if job is None or not 0 <= index < job.parts_ready:
            return None
        path = self._part_path(job_id, index)
        return path if path.exists() else None

    # -- library -----------------------------------------------------------

    def _init_db(self):
        tts.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS library (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    voice TEXT NOT NULL,
                    speed REAL NOT NULL,
                    duration REAL NOT NULL,
                    excerpt TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    text TEXT NOT NULL,
                    voice TEXT NOT NULL,
                    speed REAL NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    duration REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
            """)

    @staticmethod
    def _db() -> sqlite3.Connection:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

    def _save_to_library(self, job: Job):
        with self._db() as db:
            db.execute(
                "INSERT INTO library VALUES (?, ?, ?, ?, ?, ?, ?)",
                (job.id, job.title, job.voice, job.speed, job.duration,
                 job.text[:300], job.created_at),
            )

    def library(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM library ORDER BY created_at DESC").fetchall()
        items = [dict(r) for r in rows]
        for item in items:
            item["has_timeline"] = self._timeline_path(item["id"]).exists()
        return items

    def library_item(self, item_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM library WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

    def audio_path(self, item_id: str) -> Path | None:
        path = self._audio_path(item_id)
        return path if path.exists() else None

    def timeline_path(self, item_id: str) -> Path | None:
        path = self._timeline_path(item_id)
        return path if path.exists() else None

    def delete(self, item_id: str) -> bool:
        with self._db() as db:
            deleted = db.execute(
                "DELETE FROM library WHERE id = ?", (item_id,)).rowcount
            db.execute("DELETE FROM jobs WHERE id = ?", (item_id,))
        self._audio_path(item_id).unlink(missing_ok=True)
        self._timeline_path(item_id).unlink(missing_ok=True)
        shutil.rmtree(self._parts_dir(item_id), ignore_errors=True)
        self._jobs.pop(item_id, None)
        return bool(deleted)
