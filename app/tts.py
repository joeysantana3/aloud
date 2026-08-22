"""Kokoro TTS engine wrapper: model download, synthesis, MP3 encoding."""

import logging
import os
import subprocess
import threading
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

# One ONNX inference run scales poorly past a handful of threads, so instead of
# letting one run grab every core we run several chunks concurrently, each on a
# slice of the CPU. On 24 cores: 4 workers x 6 threads.
_CPUS = os.cpu_count() or 4
SYNTH_WORKERS = int(os.environ.get("SYNTH_WORKERS", str(max(1, min(4, _CPUS // 6)))))
INTRA_OP_THREADS = int(os.environ.get("SYNTH_THREADS", str(max(1, _CPUS // SYNTH_WORKERS))))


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
        import onnxruntime as rt
        from kokoro_onnx import Kokoro
        opts = rt.SessionOptions()
        opts.intra_op_num_threads = INTRA_OP_THREADS
        session = rt.InferenceSession(
            str(MODEL_DIR / "kokoro-v1.0.onnx"),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._kokoro = Kokoro.from_session(session, str(MODEL_DIR / "voices-v1.0.bin"))
        # espeak-based phonemization is not thread-safe; ONNX Session.run is.
        self._phoneme_lock = threading.Lock()
        log.info("engine: %d workers x %d threads", SYNTH_WORKERS, INTRA_OP_THREADS)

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
        """Synthesize one chunk; returns float32 samples at SAMPLE_RATE.

        Safe to call from multiple threads (up to SYNTH_WORKERS concurrently).
        """
        lang = "en-gb" if voice.startswith("b") else "en-us"
        with self._phoneme_lock:
            phonemes = self._kokoro.tokenizer.phonemize(text, lang)
        samples, sr = self._kokoro.create(
            phonemes, voice=voice, speed=speed, lang=lang, is_phonemes=True)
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


def mp3_duration(path: Path) -> float:
    """Exact duration of an encoded MP3, in seconds.

    ffprobe counts audio frames excluding the Xing/Info header frame, which
    makes per-part durations exactly additive under concat_mp3's stream copy
    (the concat demuxer drops each part's Info frame). Raw sample counts are
    NOT usable here: LAME pads every part to frame boundaries, which drifts
    15-20s over a 90-minute file. The exactness is a property of the current
    lame/concat pipeline; the client-side timeline rescale guard is the
    backstop if that ever changes.
    """
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr.decode(errors='replace')}")
    return float(proc.stdout.strip())


def concat_mp3(parts: list[Path], dest: Path) -> None:
    """Stitch MP3 parts into one file without re-encoding (stream copy)."""
    listfile = dest.with_suffix(".concat.txt")
    listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error",
             "-f", "concat", "-safe", "0", "-i", str(listfile),
             "-c", "copy", str(dest)],
            capture_output=True,
        )
    finally:
        listfile.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg concat failed: {proc.stderr.decode(errors='replace')}")
