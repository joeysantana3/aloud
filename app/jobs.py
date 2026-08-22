"""Synthesis job queue (single worker thread) and SQLite-backed library."""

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
_GAP = np.zeros(int(0.5 * tts.SAMPLE_RATE), dtype=np.float32)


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


class JobManager:
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._queue: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self._engine: tts.Engine | None = None
        self._init_db()
        # Part files only matter while their job is streamable in this process.
        shutil.rmtree(PARTS_DIR, ignore_errors=True)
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
        self._queue.put(job.id)
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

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

    def _run(self, job: Job):
        while self._engine is None:
            time.sleep(0.5)
        job.status = "running"
        started = time.time()
        chunks = textproc.chunk_text(job.text) or [" "]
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
            with publish_lock:
                durations[i] = len(samples) / tts.SAMPLE_RATE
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
        self._save_to_library(job)
        job.status = "done"
        elapsed = time.time() - started
        log.info("job %s: %.0fs audio in %.0fs (%.1fx realtime, %d parts)",
                 job.id, job.duration, elapsed,
                 job.duration / max(elapsed, 0.01), len(chunks))

    @staticmethod
    def _audio_path(item_id: str) -> Path:
        return tts.AUDIO_DIR / f"{item_id}.mp3"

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
        return [dict(r) for r in rows]

    def library_item(self, item_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM library WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

    def audio_path(self, item_id: str) -> Path | None:
        path = self._audio_path(item_id)
        return path if path.exists() else None

    def delete(self, item_id: str) -> bool:
        with self._db() as db:
            deleted = db.execute(
                "DELETE FROM library WHERE id = ?", (item_id,)).rowcount
        self._audio_path(item_id).unlink(missing_ok=True)
        shutil.rmtree(self._parts_dir(item_id), ignore_errors=True)
        self._jobs.pop(item_id, None)
        return bool(deleted)
