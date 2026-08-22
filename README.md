# Aloud — self-hosted text-to-speech

Mobile-first web app that turns pasted text or uploaded `.txt`/`.md` files into
natural-sounding speech using [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M)
(Apache-2.0) via ONNX Runtime on CPU. Generated audio is saved to a library so
you can convert long articles once and listen later like podcasts.

## Run

```bash
docker compose up -d --build
```

First start downloads the model (~350 MB) into `./data/models/`; the engine is
ready in under a minute after that. The app listens on **port 8880**:

- Tailscale: `http://<tailscale-ip>:8880` (or `http://<hostname>:8880` with MagicDNS)
- LAN / VPN: `http://<lan-ip>:8880`

Generated MP3s and the library database live in `./data/` — the container is
disposable, the data volume is not.

## iPhone tips

- Open the URL in Safari and use **Share → Add to Home Screen** to install it
  as an app.
- For HTTPS (nicer, and required for the offline app-shell cache):
  `tailscale serve --bg 8880`, then use `https://<hostname>.<tailnet>.ts.net`.

## Notes

- Markdown uploads are converted to clean narration text: headings and link
  text are read, code blocks are skipped.
- Performance on this machine (Ryzen AI 9 HX PRO 370, CPU inference): roughly
  4–5× realtime — a 10-minute article takes ~2 minutes to generate.
- API: `POST /api/jobs` (text or file upload), `GET /api/jobs/{id}`,
  `GET /api/library`, `GET /api/library/{id}/audio`, `DELETE /api/library/{id}`,
  `GET /api/voices`, `GET /api/health`.
- The machine's Radeon 890M iGPU is not used: ROCm support for it is still
  experimental, and Kokoro on this CPU is already several times faster than
  realtime. If a supported GPU shows up later, swap `onnxruntime` for a GPU
  build in `requirements.txt` — nothing else needs to change.
