"""tts-web: mobile-first text-to-speech app powered by Kokoro."""

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import textproc, tts
from .jobs import JobManager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tts-web")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

MAX_TEXT_CHARS = 200_000
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

manager = JobManager()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Model download + load can take minutes on first boot; don't block serving.
    asyncio.get_event_loop().run_in_executor(None, manager.start_engine)
    yield


app = FastAPI(title="tts-web", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"status": "ok", "engine_ready": manager.ready}


@app.get("/api/voices")
def voices():
    return {"ready": manager.ready, "voices": manager.voices(),
            "default": tts.DEFAULT_VOICE}


@app.post("/api/jobs")
async def create_job(
    text: str = Form(""),
    title: str = Form(""),
    voice: str = Form(tts.DEFAULT_VOICE),
    speed: float = Form(1.0),
    file: UploadFile | None = None,
):
    if file is not None:
        raw = await file.read()
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "File too large (5 MB max)")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, "File must be UTF-8 text or markdown")
        speak_text = textproc.prepare(content, file.filename)
        if not title and file.filename:
            title = Path(file.filename).stem.replace("-", " ").replace("_", " ")
    else:
        speak_text = textproc.prepare(text)

    if not speak_text:
        raise HTTPException(400, "No text to speak")
    if len(speak_text) > MAX_TEXT_CHARS:
        raise HTTPException(413, f"Text too long ({MAX_TEXT_CHARS} chars max)")
    if not 0.5 <= speed <= 2.0:
        raise HTTPException(400, "Speed must be between 0.5 and 2.0")

    job = manager.submit(speak_text, title, voice, speed)
    return {"id": job.id, "title": job.title}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = manager.get(job_id)
    if job is None:
        raise HTTPException(404, "No such job")
    return {
        "id": job.id, "title": job.title, "status": job.status,
        "progress": round(job.progress, 3), "duration": round(job.duration, 1),
        "parts_total": job.parts_total, "parts_ready": job.parts_ready,
        "error": job.error,
    }


@app.get("/api/jobs/{job_id}/parts/{index}")
def job_part(job_id: str, index: int):
    path = manager.part_path(job_id, index)
    if path is None:
        raise HTTPException(404, "Part not ready")
    return FileResponse(path, media_type="audio/mpeg")


@app.get("/api/jobs/{job_id}/chunks")
def job_chunks(job_id: str):
    """Chunk texts for the live transcript while a job streams (in-memory,
    same lifetime contract as job parts)."""
    job = manager.get(job_id)
    if job is None or not job.chunks:
        raise HTTPException(404, "No chunks for this job")
    return {"chunks": [{"text": c, "sentences": textproc.split_sentences(c)}
                       for c in job.chunks]}


@app.get("/api/library")
def library():
    return {"items": manager.library()}


@app.get("/api/library/{item_id}/audio")
def library_audio(item_id: str, download: bool = False):
    path = manager.audio_path(item_id)
    if path is None:
        raise HTTPException(404, "No audio for this id")
    item = manager.library_item(item_id)
    title = (item or {}).get("title", item_id)
    safe = re.sub(r"[^\w \-]", "", title).strip() or item_id
    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{safe}.mp3"'
    return FileResponse(path, media_type="audio/mpeg", headers=headers)


@app.get("/api/library/{item_id}/timeline")
def library_timeline(item_id: str):
    path = manager.timeline_path(item_id)
    if path is None:
        raise HTTPException(404, "No timeline for this id")
    return FileResponse(path, media_type="application/json")


@app.delete("/api/library/{item_id}")
def delete_item(item_id: str):
    if not manager.delete(item_id):
        raise HTTPException(404, "No such item")
    return {"deleted": item_id}


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
