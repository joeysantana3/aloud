# Aloud — self-hosted text-to-speech

Mobile-first web app that turns pasted text or uploaded `.txt`/`.md`/`.pdf`/web-page files into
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

The local compose file raises `MAX_TEXT_CHARS` to 1.2M (~300–400 book pages),
so full-length PDFs convert locally; the Render deployment keeps the default
200k cap, sized to its 2-CPU plan. Don't restart the container mid-book — an
interrupted job starts over from scratch.

## Deploy to Render

`render.yaml` defines the whole deployment: one Docker web service (Pro
plan, 2 CPU / 4 GB) with a 10 GB persistent disk mounted at `/data` for the
models, library DB, and MP3s.

```bash
render blueprint launch    # from the repo root, with the Render CLI logged in
```

Notes:

- **Auth.** The blueprint generates an `APP_TOKEN`; grab it from the service's
  environment in the dashboard (or `render services env`). The web app asks
  for it once and keeps a year-long cookie; API calls can send
  `Authorization: Bearer <token>` instead. Unset the variable to turn auth
  off (e.g. when back behind Tailscale).
- **First boot** downloads the ~350 MB model onto the disk; later boots reuse
  it. The health check (`/api/health`) passes while the engine warms up.
- **Deploys restart the service** (persistent disks rule out zero-downtime
  deploys). That's accounted for: jobs are persisted in SQLite and any job
  interrupted mid-generation is re-queued from scratch on boot — the app's
  poll loop rides through it.
- **Speed.** Pro (2 CPU) should be moderately faster than realtime; if it
  isn't keeping up for you, bump `plan` to `pro plus` (4 CPU).

## iPhone tips

- Open the URL in Safari and use **Share → Add to Home Screen** to install it
  as an app.
- For HTTPS (nicer, and required for the offline app-shell cache):
  `tailscale serve --bg 8880`, then use `https://<hostname>.<tailnet>.ts.net`.

## Notes

- Markdown uploads are converted to clean narration text: headings and link
  text are read, code blocks are skipped.
- Web pages work too: upload `.html` or an `.mht`/`.mhtml` single-file
  archive (Android Chrome's "Download page"). The main article text is
  narrated; navigation, sidebars, footers, and scripts are skipped, and the
  page title becomes the item title.
- PDFs are extracted to flowing prose: repeated headers/footers and page
  numbers are dropped, wrapped and hyphenated lines are rejoined, and
  paragraphs split across pages are merged so sentence pauses (and the synced
  transcript) land where they should. Scanned/image-only PDFs aren't
  supported (no OCR) and are rejected with a clear error.
- Performance on this machine (Ryzen AI 9 HX PRO 370, CPU inference): roughly
  4–5× realtime — a 10-minute article takes ~2 minutes to generate.
- API: `POST /api/jobs` (text or file upload), `GET /api/jobs/{id}`,
  `GET /api/library`, `GET /api/library/{id}/audio`, `DELETE /api/library/{id}`,
  `GET /api/voices`, `GET /api/health`.
- The machine's Radeon 890M iGPU is not used: ROCm support for it is still
  experimental, and Kokoro on this CPU is already several times faster than
  realtime. If a supported GPU shows up later, swap `onnxruntime` for a GPU
  build in `requirements.txt` — nothing else needs to change.
