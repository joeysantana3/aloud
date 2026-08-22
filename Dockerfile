FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg espeak-ng curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

ENV DATA_DIR=/data
EXPOSE 8880

# Render ignores Docker HEALTHCHECK (it uses healthCheckPath); kept for local.
HEALTHCHECK --interval=30s --timeout=5s --start-period=300s \
    CMD curl -fs http://localhost:${PORT:-8880}/api/health || exit 1

# Render injects PORT; default keeps local docker-compose on 8880.
# --workers 1 is load-bearing: Render also injects WEB_CONCURRENCY=2, which
# uvicorn silently honors — but job state and the engine live in-process,
# so this app must be exactly one process.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8880} --workers 1"]
