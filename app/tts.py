"""Kokoro TTS engine wrapper: model download, synthesis, MP3 encoding."""

import logging
import os
import subprocess
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger("tts-web")

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
MODEL_DIR = DATA_DIR / "models"
AUDIO_DIR = DATA_DIR / "audio"

_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
MODEL_FILES = {
    "kokoro-v1.0.onnx": f"{_RELEASE}/kokoro-v1.0.onnx",
    "voices-v1.0.bin": f"{_RELEASE}/voices-v1.0.bin",
}

# Friendly labels for the most useful English voices, shown first in the UI.
# Prefix key: a=American, b=British; f=female, m=male.
CURATED_VOICES = {
    "af_heart": "Heart (US female)",
    "af_bella": "Bella (US female)",
    "af_nicole": "Nicole (US female, soft)",
    "af_sky": "Sky (US female)",
    "am_michael": "Michael (US male)",
    "am_fenrir": "Fenrir (US male)",
    "am_puck": "Puck (US male)",
    "bf_emma": "Emma (UK female)",
    "bf_isabella": "Isabella (UK female)",
    "bm_george": "George (UK male)",
    "bm_fable": "Fable (UK male)",
}

DEFAULT_VOICE = "af_heart"
SAMPLE_RATE = 24000


def ensure_models() -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    for name, url in MODEL_FILES.items():
        dest = MODEL_DIR / name
        if dest.exists():
            continue
        log.info("downloading %s ...", name)
        tmp = dest.with_suffix(".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.rename(dest)
        log.info("downloaded %s (%.1f MB)", name, dest.stat().st_size / 1e6)


class Engine:
    def __init__(self):
        ensure_models()
        from kokoro_onnx import Kokoro
        self._kokoro = Kokoro(
            str(MODEL_DIR / "kokoro-v1.0.onnx"),
            str(MODEL_DIR / "voices-v1.0.bin"),
        )

    def voices(self) -> list[dict]:
        available = set(self._kokoro.get_voices())
        result = [
            {"id": vid, "label": label, "curated": True}
            for vid, label in CURATED_VOICES.items()
            if vid in available
        ]
        result += [
            {"id": vid, "label": vid, "curated": False}
            for vid in sorted(available - set(CURATED_VOICES))
        ]
        return result

    def synthesize(self, text: str, voice: str, speed: float) -> np.ndarray:
        """Synthesize one chunk; returns float32 samples at SAMPLE_RATE."""
        lang = "en-gb" if voice.startswith("b") else "en-us"
        samples, sr = self._kokoro.create(text, voice=voice, speed=speed, lang=lang)
        assert sr == SAMPLE_RATE, f"unexpected sample rate {sr}"
        return samples


def encode_mp3(samples: np.ndarray, dest: Path) -> None:
    """Encode float32 mono samples to MP3 via ffmpeg."""
    proc = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "-",
         "-codec:a", "libmp3lame", "-b:a", "96k", str(dest)],
        input=samples.astype(np.float32).tobytes(),
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode(errors='replace')}")
