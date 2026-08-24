"""tts-web: mobile-first text-to-speech app powered by Kokoro."""

import asyncio
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import textproc, tts
from .jobs import JobManager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tts-web")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# Default suits the Render plan (~1.2x realtime); raise it where the hardware
# can chew through a whole book — docker-compose.yml sets it high for local use.
MAX_TEXT_CHARS = int(os.environ.get("MAX_TEXT_CHARS", "200000"))
# .mht archives bundle base64 images we discard, so the cap is generous.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

manager = JobManager()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Model download + load can take minutes on first boot; don't block serving.
    asyncio.get_event_loop().run_in_executor(None, manager.start_engine)
    yield


app = FastAPI(title="tts-web", lifespan=lifespan)

# -- auth --------------------------------------------------------------------
# Set APP_TOKEN when the app is reachable from the public internet (Render).
# Unset = auth off, for LAN/Tailscale deployments. The browser exchanges the
# token for a long-lived HttpOnly cookie so <audio> and download links work
# without header plumbing; Bearer is accepted too for curl/scripts.

APP_TOKEN = os.environ.get("APP_TOKEN", "")
AUTH_COOKIE = "aloud_auth"
AUTH_COOKIE_MAX_AGE = 365 * 86400


def _token_ok(candidate: str) -> bool:
    return bool(candidate) and secrets.compare_digest(candidate, APP_TOKEN)


def require_auth(request: Request):
    if not APP_TOKEN:
        return
    bearer = request.headers.get("authorization", "")
    if bearer.startswith("Bearer ") and _token_ok(bearer[7:]):
        return
    if _token_ok(request.cookies.get(AUTH_COOKIE, "")):
        return
    raise HTTPException(401, "Not authorized")


@app.post("/api/auth/login")
def login(request: Request, response: Response, token: str = Form("")):
    if not APP_TOKEN:
        return {"auth": "off"}
    if not _token_ok(token):
        raise HTTPException(401, "Wrong token")
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(AUTH_COOKIE, token, max_age=AUTH_COOKIE_MAX_AGE,
                        httponly=True, secure=secure, samesite="lax")
    return {"auth": "ok"}


@app.get("/api/health")
def health():
    return {"status": "ok", "engine_ready": manager.ready}


api = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])


@api.get("/voices")
def voices():
    return {"ready": manager.ready, "voices": manager.voices(),
            "default": tts.DEFAULT_VOICE}


@api.post("/jobs")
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
            raise HTTPException(413, "File too large (25 MB max)")
        try:
            # PDF/MHT parsing can take seconds; keep it off the event loop.
            speak_text, doc_title = await run_in_threadpool(
                textproc.prepare_upload, raw, file.filename)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not title:
            title = doc_title or ""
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


@api.get("/jobs/{job_id}")
def job_status(job_id: str):
    state = manager.job_state(job_id)
    if state is None:
        raise HTTPException(404, "No such job")
    return state


@api.get("/jobs/{job_id}/parts/{index}")
def job_part(job_id: str, index: int):
    path = manager.part_path(job_id, index)
    if path is None:
        raise HTTPException(404, "Part not ready")
    return FileResponse(path, media_type="audio/mpeg")


@api.get("/jobs/{job_id}/chunks")
def job_chunks(job_id: str):
    """Chunk texts for the live transcript while a job streams (in-memory,
    same lifetime contract as job parts)."""
    job = manager.get(job_id)
    if job is None or not job.chunks:
        raise HTTPException(404, "No chunks for this job")
    return {"chunks": [{"text": c, "sentences": textproc.split_sentences(c)}
                       for c in job.chunks]}


@api.get("/library")
def library():
    return {"items": manager.library()}


@api.get("/library/{item_id}/audio")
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


@api.get("/library/{item_id}/timeline")
def library_timeline(item_id: str):
    path = manager.timeline_path(item_id)
    if path is None:
        raise HTTPException(404, "No timeline for this id")
    return FileResponse(path, media_type="application/json")


@api.delete("/library/{item_id}")
def delete_item(item_id: str):
    if not manager.delete(item_id):
        raise HTTPException(404, "No such item")
    return {"deleted": item_id}


app.include_router(api)
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
