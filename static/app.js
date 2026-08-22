/* Aloud frontend: compose → job polling → library + player. */

const $ = (id) => document.getElementById(id);

const els = {
  text: $("text"), charCount: $("charCount"), listenEst: $("listenEst"),
  uploadBtn: $("uploadBtn"), fileInput: $("fileInput"),
  fileChip: $("fileChip"), fileName: $("fileName"), fileClear: $("fileClear"),
  voice: $("voice"), speed: $("speed"), speedVal: $("speedVal"), title: $("title"),
  generate: $("generate"), progress: $("progress"), meter: $("meter"),
  progressLabel: $("progressLabel"), statusDot: $("statusDot"),
  libList: $("libList"), libEmpty: $("libEmpty"),
  player: $("player"), playerTitle: $("playerTitle"), audio: $("audio"),
  seek: $("seek"), curTime: $("curTime"), durTime: $("durTime"),
  playPause: $("playPause"), back10: $("back10"), fwd10: $("fwd10"),
  iconPlay: $("iconPlay"), iconPause: $("iconPause"),
  rate: $("rate"), transcriptBtn: $("transcriptBtn"),
  transcript: $("transcript"), transcriptTitle: $("transcriptTitle"),
  transcriptClose: $("transcriptClose"), transcriptBody: $("transcriptBody"),
  followBtn: $("followBtn"),
  authGate: $("authGate"), authForm: $("authForm"),
  authToken: $("authToken"), authError: $("authError"),
};

/* ---------- auth ---------- */

// Hosted deployments require a token (APP_TOKEN on the server); the login
// endpoint sets an HttpOnly cookie so audio/downloads authenticate too.
let authRequired = false;

function showAuthGate() {
  if (authRequired) return;
  authRequired = true;
  els.authGate.hidden = false;
  els.authToken.focus();
}

// fetch that routes 401s to the auth gate instead of the normal error paths.
async function api(url, opts) {
  const res = await fetch(url, opts);
  if (res.status === 401) {
    showAuthGate();
    const err = new Error("Locked — enter the access token");
    err.auth = true;
    throw err;
  }
  return res;
}

els.authForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  els.authError.hidden = true;
  const form = new FormData();
  form.append("token", els.authToken.value);
  try {
    const res = await fetch("/api/auth/login", { method: "POST", body: form });
    if (!res.ok) throw new Error();
    location.reload(); // reboot with the cookie in place
  } catch {
    els.authError.hidden = false;
  }
});

const METER_BARS = 28;
let playingId = null;
// Live-stream state while a job is generating: parts play back-to-back, then
// the player hands off to the finished file at the next part boundary.
let stream = null;

/* ---------- compose ---------- */

function updateCounts() {
  const n = els.text.value.length;
  els.charCount.textContent = `${n.toLocaleString()} character${n === 1 ? "" : "s"}`;
  // ~900 characters ≈ one minute of speech at normal pace
  els.listenEst.textContent = n > 200 ? `≈ ${Math.max(1, Math.round(n / 900))} min listen` : "";
}
els.text.addEventListener("input", updateCounts);

els.uploadBtn.addEventListener("click", () => els.fileInput.click());
els.fileInput.addEventListener("change", () => {
  const file = els.fileInput.files[0];
  if (!file) return;
  els.fileName.textContent = file.name;
  els.fileChip.hidden = false;
});
els.fileClear.addEventListener("click", () => {
  els.fileInput.value = "";
  els.fileChip.hidden = true;
});

els.speed.addEventListener("input", () => {
  els.speedVal.textContent = `${Number(els.speed.value).toFixed(2).replace(/0$/, "")}×`;
});

/* ---------- voices / engine status ---------- */

async function loadVoices() {
  try {
    const res = await api("/api/voices");
    const data = await res.json();
    if (!data.ready) {
      els.statusDot.classList.remove("ready");
      els.generate.disabled = true;
      els.generate.textContent = "Voice engine warming up…";
      setTimeout(loadVoices, 3000);
      return;
    }
    els.statusDot.classList.add("ready");
    els.statusDot.title = "Voice engine ready";
    els.generate.disabled = false;
    els.generate.textContent = "Read it aloud";
    if (!els.voice.options.length) {
      const curated = data.voices.filter((v) => v.curated);
      const rest = data.voices.filter((v) => !v.curated);
      for (const v of curated) els.voice.add(new Option(v.label, v.id));
      if (rest.length) {
        const group = document.createElement("optgroup");
        group.label = "More voices";
        for (const v of rest) group.append(new Option(v.label, v.id));
        els.voice.append(group);
      }
      els.voice.value = data.default;
    }
  } catch (err) {
    if (!err.auth) setTimeout(loadVoices, 3000);
  }
}

/* ---------- generate + poll ---------- */

function buildMeter() {
  els.meter.replaceChildren();
  // Heights vary like a waveform so the meter reads as sound, not a loading bar.
  for (let i = 0; i < METER_BARS; i++) {
    const bar = document.createElement("i");
    const h = 25 + 65 * Math.abs(Math.sin(i * 1.7) * Math.cos(i * 0.55));
    bar.style.height = `${h}%`;
    els.meter.append(bar);
  }
}

function paintMeter(progress) {
  const lit = Math.round(progress * METER_BARS);
  [...els.meter.children].forEach((bar, i) => {
    bar.classList.toggle("lit", i < lit);
    bar.classList.toggle("head", i === lit);
  });
}

els.generate.addEventListener("click", async () => {
  const file = els.fileInput.files[0];
  const text = els.text.value.trim();
  if (!file && !text) {
    els.text.focus();
    return;
  }
  const form = new FormData();
  form.append("title", els.title.value);
  form.append("voice", els.voice.value);
  form.append("speed", els.speed.value);
  if (file) form.append("file", file);
  else form.append("text", text);

  unlockAudio(); // must happen inside the tap, before the async work below

  els.generate.disabled = true;
  els.progress.hidden = false;
  els.meter.classList.add("running");
  buildMeter();
  setProgressLabel("Sending…");

  try {
    const res = await api("/api/jobs", { method: "POST", body: form });
    if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
    const { id } = await res.json();
    await pollJob(id);
  } catch (err) {
    setProgressLabel(err.message || "Something went wrong", true);
  } finally {
    els.generate.disabled = false;
    els.meter.classList.remove("running");
  }
});

function setProgressLabel(msg, isError = false) {
  els.progressLabel.textContent = msg;
  els.progressLabel.classList.toggle("error", isError);
}

async function pollJob(id) {
  while (true) {
    const res = await api(`/api/jobs/${id}`);
    if (!res.ok) throw new Error("Lost track of the job");
    const job = await res.json();
    if (job.status === "error") throw new Error(job.error || "Generation failed");
    syncStream(job);
    if (job.status === "done") {
      paintMeter(1);
      setProgressLabel(`Done — ${fmtDuration(job.duration)} of audio`);
      await loadLibrary();
      // If the live stream is (or was) playing, it hands off to the full file
      // at the next part boundary; only autoplay when nothing is playing.
      if (!stream && playingId === null) play(id, job.title, true);
      return;
    }
    paintMeter(job.progress);
    const pct = Math.round(job.progress * 100);
    setProgressLabel(job.status === "queued" ? "Waiting in line…"
      : stream && stream.id === id ? `Reading… ${pct}% — playing as it goes`
      : `Reading… ${pct}%`);
    await new Promise((r) => setTimeout(r, 1000));
  }
}

/* ---------- live streaming while generating ---------- */

// iOS only allows audio.play() on an element that has played during a user
// gesture. Priming it with a silent clip on the Generate tap unlocks the
// element so streaming can start later from the polling loop.
const SILENT_WAV = "data:audio/wav;base64,UklGRjQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YRAAAAAAAAAAAAAAAAAAAAAAAAAA";
let audioUnlocked = false;

function unlockAudio() {
  // Anything played this session (playingId set, stream live, or currently
  // audible) means the element is already unlocked — don't touch its src.
  if (audioUnlocked || playingId !== null || stream || !els.audio.paused) {
    audioUnlocked = true;
    return;
  }
  els.audio.src = SILENT_WAV;
  els.audio.play().then(() => {
    audioUnlocked = true;
    els.audio.pause();
  }).catch(() => {});
}

function syncStream(job) {
  if (stream && stream.id === job.id) {
    stream.ready = job.parts_ready;
    stream.total = job.parts_total;
    stream.done = job.status === "done";
    if (stream.waiting && (stream.done || stream.index + 1 < stream.ready)) {
      stream.waiting = false;
      streamAdvance();
    }
    return;
  }
  // Start listening as soon as the first part exists — unless the user is
  // actively listening to something else right now (paused/finished audio
  // doesn't count, or one library tap would suppress streaming all session).
  if (!stream && job.parts_ready > 0 && job.status !== "done" &&
      (playingId === null || playingId === job.id || els.audio.paused)) {
    stream = { id: job.id, title: job.title, index: -1, offset: 0, waiting: false,
               ready: job.parts_ready, total: job.parts_total, done: false,
               durs: [] }; // measured length of each part we've loaded
    playingId = job.id;
    els.player.hidden = false;
    els.playerTitle.textContent = `${job.title} — live`;
    setLiveMode(true);
    setMediaSession(`${job.title} — live`);
    clearTranscript();
    loadLiveChunks(job.id);
    document.querySelectorAll(".lib-item").forEach((el) =>
      el.classList.toggle("playing", el.dataset.id === job.id));
    streamAdvance();
  }
}

function streamAdvance() {
  if (!stream) return;
  const next = stream.index + 1;
  if (stream.done) {
    streamHandoff();
    return;
  }
  if (next < stream.ready) {
    streamSeekTo(next, 0);
  } else {
    stream.waiting = true; // buffer underrun — resume on next poll
  }
}

// Sum of the lengths of parts before `n`. Parts are only ever visited
// sequentially or one step at a time, so every part at or below the highest
// index reached has a recorded length.
function sumDurs(n) {
  let t = 0;
  for (let i = 0; i < n; i++) t += stream.durs[i] || 0;
  return t;
}

function streamSeekTo(index, offset) {
  stream.index = index;
  stream.offset = sumDurs(index);
  els.audio.src = `/api/jobs/${stream.id}/parts/${index}`;
  if (offset > 0) {
    els.audio.addEventListener("loadedmetadata", () => {
      if (!stream || stream.index !== index) return;
      els.audio.currentTime = Math.min(offset, Math.max((els.audio.duration || offset) - 0.05, 0));
    }, { once: true });
  }
  els.audio.play().catch(() => {});
}

// ±10s during live streaming: skip within the current part, or hop across a
// part boundary when the jump crosses one (earlier parts stay fetchable).
function streamSkip(delta) {
  if (!stream || stream.index < 0) return;
  const dur = els.audio.duration || 0;
  const t = els.audio.currentTime + delta;
  if (t < 0 && stream.index > 0) {
    streamSeekTo(stream.index - 1, Math.max(0, (stream.durs[stream.index - 1] || 0) + t));
  } else if (dur && t > dur && stream.index + 1 < stream.ready) {
    streamSeekTo(stream.index + 1, t - dur);
  } else {
    els.audio.currentTime = Math.max(0, dur ? Math.min(t, dur) : t);
    if (stream.waiting) {
      // We were stalled at this part's end; rewinding un-stalls playback and
      // the part's `ended` will re-attempt the advance.
      stream.waiting = false;
      els.audio.play().catch(() => {});
    }
  }
  updateSeekUI();
}

// Generation finished: swap to the complete file, keeping the position, so
// scrubbing and download-length are correct.
async function streamHandoff() {
  const s = stream;
  stream = null;
  els.playerTitle.textContent = s.title;
  setLiveMode(false);
  setMediaSession(s.title);
  // The timeline knows the exact boundary of the next part in the final
  // file. Accumulated part durations undershoot it: browsers trim LAME
  // gapless padding per part, which adds up over hundreds of parts.
  let offset = s.durs.slice(0, s.index + 1).reduce((a, b) => a + (b || 0), 0);
  let timeline = null;
  try {
    const res = await fetch(`/api/library/${s.id}/timeline`);
    if (res.ok) timeline = await res.json();
  } catch {}
  const exact = timeline?.chunks?.[s.index + 1]?.start;
  if (exact != null) offset = exact;
  els.audio.src = `/api/library/${s.id}/audio`;
  els.audio.addEventListener("loadedmetadata", () => {
    els.audio.currentTime = Math.min(offset, els.audio.duration || offset);
  }, { once: true });
  els.audio.play().catch(() => {});
  if (timeline) setTimeline(s.id, timeline);
  else clearTranscript();
}

els.audio.addEventListener("ended", () => {
  if (stream) {
    streamAdvance(); // offset is derived from recorded part lengths
    return;
  }
  // Finished a library item: forget the resume point so it restarts fresh.
  if (playingId) clearPosition(playingId);
});

/* ---------- library ---------- */

function fmtDuration(secs) {
  const m = Math.floor(secs / 60);
  const s = Math.round(secs % 60);
  return m ? `${m}m ${s.toString().padStart(2, "0")}s` : `${s}s`;
}

function fmtDate(ts) {
  return new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

// Deterministic mini waveform from the item id.
function miniWave(id) {
  const wave = document.createElement("div");
  wave.className = "lib-wave";
  let seed = [...id].reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7);
  for (let i = 0; i < 20; i++) {
    seed = (seed * 1103515245 + 12345) >>> 0;
    const bar = document.createElement("i");
    bar.style.height = `${20 + (seed % 80)}%`;
    wave.append(bar);
  }
  return wave;
}

async function loadLibrary() {
  try {
    const res = await api("/api/library");
    const { items } = await res.json();
    els.libEmpty.hidden = items.length > 0;
    els.libList.replaceChildren(...items.map(renderItem));
  } catch {} // auth gate (or a blip); the reload after login repaints
}

function renderItem(item) {
  const li = document.createElement("li");
  li.className = "lib-item";
  li.dataset.id = item.id;
  if (item.id === playingId) li.classList.add("playing");

  const playBtn = document.createElement("button");
  playBtn.className = "lib-play";
  playBtn.textContent = "▶";
  playBtn.setAttribute("aria-label", `Play ${item.title}`);
  playBtn.addEventListener("click", () => play(item.id, item.title, item.has_timeline));

  const main = document.createElement("div");
  main.className = "lib-main";
  const title = document.createElement("div");
  title.className = "lib-title";
  title.textContent = item.title;
  const meta = document.createElement("div");
  meta.className = "lib-meta";
  meta.textContent = `${fmtDuration(item.duration)} · ${item.voice} · ${fmtDate(item.created_at)}`;
  const resumeAt = savedPosition(item.id);
  if (resumeAt) {
    const marker = document.createElement("span");
    marker.className = "lib-resume";
    marker.textContent = ` · at ${fmtTime(resumeAt)}`;
    meta.append(marker);
  }
  main.append(title, meta, miniWave(item.id));

  const actions = document.createElement("div");
  actions.className = "lib-actions";
  const dl = document.createElement("a");
  dl.href = `/api/library/${item.id}/audio?download=true`;
  dl.textContent = "Download";
  const del = document.createElement("button");
  del.className = "delete";
  del.textContent = "Delete";
  del.addEventListener("click", async () => {
    if (!confirm(`Delete “${item.title}”?`)) return;
    await fetch(`/api/library/${item.id}`, { method: "DELETE" });
    clearPosition(item.id);
    if (playingId === item.id) stopPlayer();
    loadLibrary();
  });
  actions.append(dl, del);

  li.append(playBtn, main, actions);
  return li;
}

/* ---------- player ---------- */

const SKIP_SECS = 10;
let scrubbing = false;
let lastSaved = 0;

function fmtTime(secs) {
  const s = Math.max(0, Math.floor(secs || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/* Per-item resume points, so an hour-long piece picks up where you left off. */
const posKey = (id) => `aloud:pos:${id}`;

function savedPosition(id) {
  try {
    const t = Number(localStorage.getItem(posKey(id)));
    return Number.isFinite(t) && t > 5 ? t : 0;
  } catch { return 0; }
}

function savePosition() {
  if (stream || !playingId) return;
  const t = els.audio.currentTime;
  try {
    if (t > 5 && t < (els.audio.duration || Infinity) - 5) {
      localStorage.setItem(posKey(playingId), String(Math.floor(t)));
    }
  } catch {}
}

function clearPosition(id) {
  try { localStorage.removeItem(posKey(id)); } catch {}
}

function setLiveMode(on) {
  // Only the scrubber is disabled while streaming (total length is unknown);
  // ±10s skips work across ready parts via streamSkip.
  els.seek.disabled = on;
  if (on) {
    els.seek.value = 0;
    els.seek.style.setProperty("--played", "0%");
    els.durTime.textContent = "live";
  }
}

function updateSeekUI() {
  if (scrubbing || stream) {
    if (stream) els.curTime.textContent = fmtTime(stream.offset + els.audio.currentTime);
    return;
  }
  const dur = els.audio.duration;
  if (Number.isFinite(dur) && dur > 0) {
    els.seek.max = dur;
    els.durTime.textContent = fmtTime(dur);
  }
  els.seek.value = els.audio.currentTime;
  els.curTime.textContent = fmtTime(els.audio.currentTime);
  els.seek.style.setProperty("--played",
    `${dur ? (els.audio.currentTime / dur) * 100 : 0}%`);
}

function setPlayIcon(playing) {
  // toggleAttribute, not .hidden: these are SVG elements, and the hidden
  // IDL property only exists on HTML elements (silently a no-op here).
  els.iconPlay.toggleAttribute("hidden", playing);
  els.iconPause.toggleAttribute("hidden", !playing);
  els.playPause.setAttribute("aria-label", playing ? "Pause" : "Play");
}

function skipBy(delta) {
  if (stream) { streamSkip(delta); return; }
  const dur = els.audio.duration || Infinity;
  els.audio.currentTime = Math.min(Math.max(0, els.audio.currentTime + delta), dur);
  updateSeekUI();
}

els.playPause.addEventListener("click", () => {
  if (els.audio.paused) els.audio.play().catch(() => {});
  else els.audio.pause();
});
els.back10.addEventListener("click", () => skipBy(-SKIP_SECS));
els.fwd10.addEventListener("click", () => skipBy(SKIP_SECS));

// Dragging previews the timestamp; releasing commits the seek. The label
// turns amber while scrubbing so you can land on an exact time.
els.seek.addEventListener("input", () => {
  scrubbing = true;
  els.seek.closest(".scrub-row").classList.add("scrubbing");
  els.curTime.textContent = fmtTime(els.seek.value);
  els.seek.style.setProperty("--played",
    `${els.seek.max ? (els.seek.value / els.seek.max) * 100 : 0}%`);
});
els.seek.addEventListener("change", () => {
  scrubbing = false;
  els.seek.closest(".scrub-row").classList.remove("scrubbing");
  els.audio.currentTime = Number(els.seek.value);
  updateSeekUI();
});

els.audio.addEventListener("loadedmetadata", () => {
  if (stream && stream.index >= 0) stream.durs[stream.index] = els.audio.duration || 0;
  updateSeekUI();
  syncPositionState();
  // Safari can reset the rate on src changes despite defaultPlaybackRate.
  if (els.audio.playbackRate !== rate) els.audio.playbackRate = rate;
  tlFactorCheck();
  tlTick();
});
els.audio.addEventListener("seeked", () => { savePosition(); syncPositionState(); tlTick(); });
els.audio.addEventListener("play", () => { setPlayIcon(true); syncPositionState(); tlTick(); });
els.audio.addEventListener("pause", () => { setPlayIcon(false); savePosition(); });
els.audio.addEventListener("timeupdate", () => {
  updateSeekUI();
  tlTick(); // ~4Hz fallback for when rAF is throttled (Low Power Mode)
  const now = Date.now();
  if (now - lastSaved > 3000) { lastSaved = now; savePosition(); }
});
window.addEventListener("pagehide", savePosition);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") savePosition();
  else tlTick(); // rAF was paused while backgrounded; catch up immediately
});

/* Lock-screen / control-center: named skip actions replace the default
   prev/next-track buttons with ±10s on iOS. */
function syncPositionState() {
  if (!("mediaSession" in navigator)) return;
  const dur = els.audio.duration;
  if (!stream && Number.isFinite(dur) && dur > 0) {
    try {
      navigator.mediaSession.setPositionState({
        duration: dur,
        playbackRate: els.audio.playbackRate,
        position: Math.min(els.audio.currentTime, dur),
      });
    } catch {}
  }
}

function setMediaSession(title) {
  if (!("mediaSession" in navigator)) return;
  navigator.mediaSession.metadata = new MediaMetadata({
    title, artist: "Aloud",
    artwork: [{ src: "/icons/apple-touch-icon.png", sizes: "180x180", type: "image/png" }],
  });
}

if ("mediaSession" in navigator) {
  const ms = navigator.mediaSession;
  ms.setActionHandler("play", () => els.audio.play().catch(() => {}));
  ms.setActionHandler("pause", () => els.audio.pause());
  ms.setActionHandler("seekbackward", (e) => skipBy(-(e.seekOffset || SKIP_SECS)));
  ms.setActionHandler("seekforward", (e) => skipBy(e.seekOffset || SKIP_SECS));
  try {
    ms.setActionHandler("seekto", (e) => {
      if (stream) return;
      els.audio.currentTime = e.seekTime;
      updateSeekUI();
    });
  } catch {}
}

/* ---------- playback speed ---------- */

// Live playback speed, on top of the generation-time voice pace baked into
// the audio (effective speed = pace × rate). Capped at 2× — some Safari
// versions mute above that.
const RATES = [0.75, 1, 1.25, 1.5, 1.75, 2];
let rate = (() => {
  try {
    const r = Number(localStorage.getItem("aloud:rate"));
    return RATES.includes(r) ? r : 1;
  } catch { return 1; }
})();

function applyRate(r) {
  rate = r;
  // Both: load() resets playbackRate to defaultPlaybackRate, and stream
  // mode swaps src on every part.
  els.audio.defaultPlaybackRate = r;
  els.audio.playbackRate = r;
  els.rate.textContent = `${r}×`;
}

els.rate.addEventListener("click", () => {
  const next = RATES[(RATES.indexOf(rate) + 1) % RATES.length];
  applyRate(next);
  try { localStorage.setItem("aloud:rate", String(next)); } catch {}
});

els.audio.addEventListener("ratechange", () => { syncPositionState(); tlTick(); });
window.addEventListener("pageshow", (e) => {
  if (e.persisted) { applyRate(rate); tlTick(); } // restored from bfcache
});

/* ---------- transcript ---------- */

// Sync is derived from audio.currentTime only — the media timeline is
// unaffected by playbackRate, seeks, and pauses, so the transcript cannot
// drift by construction. Chunk boundaries in the timeline are exact
// (measured from encoded parts server-side); sentence cues interpolate
// within a chunk and re-anchor at every boundary.
let tl = null; // {cues, chunks, duration, factor, activeIdx, itemId, live}
let tlFollow = true;
let tlRaf = 0;
let tlScrollAt = 0; // last programmatic scroll, to ignore its scroll events
const REDUCED_MOTION = matchMedia("(prefers-reduced-motion: reduce)").matches;

function clearTranscript() {
  tl = null;
  stopTlLoop();
  els.transcript.hidden = true;
  els.transcriptBtn.hidden = true;
  els.transcriptBody.replaceChildren();
}

async function loadTimeline(id) {
  try {
    const res = await fetch(`/api/library/${id}/timeline`);
    if (!res.ok) return null;
    const data = await res.json();
    if (playingId !== id || stream) return null; // switched away meanwhile
    setTimeline(id, data);
    return data;
  } catch { return null; }
}

function setTimeline(id, data) {
  tl = { cues: data.cues, chunks: data.chunks, duration: data.duration,
         factor: 1, activeIdx: -1, itemId: id, live: false };
  els.transcript.classList.remove("live");
  els.transcriptBtn.hidden = false;
  renderTranscript();
  tlFactorCheck();
  tlTick();
}

// While a job streams, sentence times are unknown; the current part index is
// exact by definition, and sentences within the playing part interpolate
// over the part's own duration.
async function loadLiveChunks(id) {
  try {
    const res = await fetch(`/api/jobs/${id}/chunks`);
    if (!res.ok) return;
    const data = await res.json();
    if (!stream || stream.id !== id) return;
    const cues = [];
    data.chunks.forEach((c, i) => {
      const total = c.sentences.reduce((a, s) => a + s.length, 0) || 1;
      let off = 0;
      for (const s of c.sentences) {
        cues.push({ text: s, chunk: i, fracEnd: (off + s.length) / total });
        off += s.length;
      }
    });
    tl = { cues, chunks: null, duration: 0, factor: 1, activeIdx: -1,
           itemId: id, live: true };
    els.transcript.classList.add("live");
    els.transcriptBtn.hidden = false;
    renderTranscript();
    tlTick();
  } catch {}
}

function renderTranscript() {
  els.transcriptTitle.textContent = els.playerTitle.textContent;
  const frag = document.createDocumentFragment();
  for (const cue of tl.cues) {
    const p = document.createElement("p");
    p.className = "cue";
    p.textContent = cue.text;
    frag.append(p);
  }
  els.transcriptBody.replaceChildren(frag);
  tl.activeIdx = -1;
}

function cueIndexAt(t) {
  const cues = tl.cues;
  let lo = 0, hi = cues.length - 1, ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (cues[mid].start <= t) { ans = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  return ans;
}

function tlTick() {
  if (!tl || els.transcript.hidden) return;
  let idx;
  if (tl.live) {
    if (!stream || stream.index < 0) return;
    const last = stream.index >= stream.total - 1;
    const speech = Math.max((els.audio.duration || 0) - (last ? 0 : 0.5), 0.001);
    const p = Math.min(els.audio.currentTime / speech, 0.999);
    idx = tl.cues.findIndex((c) => c.chunk === stream.index && p < c.fracEnd);
    if (idx === -1) return;
  } else {
    idx = cueIndexAt(els.audio.currentTime / tl.factor);
  }
  setActiveCue(idx);
}

function setActiveCue(idx) {
  if (idx === tl.activeIdx) return;
  const kids = els.transcriptBody.children;
  if (tl.activeIdx >= 0) kids[tl.activeIdx]?.classList.remove("active");
  const el = kids[idx];
  if (!el) return;
  el.classList.add("active");
  tl.activeIdx = idx;
  if (tlFollow) scrollToCue(el);
}

function scrollToCue(el) {
  const box = els.transcriptBody;
  tlScrollAt = Date.now();
  box.scrollTo({
    top: el.offsetTop - box.clientHeight / 2 + el.offsetHeight / 2,
    behavior: REDUCED_MOTION ? "auto" : "smooth",
  });
}

// Guard #4: if the browser disagrees with the timeline about total length,
// rescale at lookup time (scalar factor; the timeline itself is never
// mutated). Should stay ~1.0 — insurance, not a crutch.
function tlFactorCheck() {
  if (!tl || tl.live || stream) return;
  const dur = els.audio.duration;
  if (!Number.isFinite(dur) || dur <= 0 || !tl.duration) return;
  tl.factor = Math.abs(dur - tl.duration) > 1.5 ? dur / tl.duration : 1;
}
els.audio.addEventListener("durationchange", tlFactorCheck);

function startTlLoop() {
  stopTlLoop();
  const loop = () => { tlTick(); tlRaf = requestAnimationFrame(loop); };
  tlRaf = requestAnimationFrame(loop);
}
function stopTlLoop() {
  if (tlRaf) cancelAnimationFrame(tlRaf);
  tlRaf = 0;
}

els.transcriptBtn.addEventListener("click", () => {
  els.transcript.hidden = false;
  tlFollow = true;
  els.followBtn.hidden = true;
  if (tl) tl.activeIdx = -1; // force re-highlight + centering scroll
  tlTick();
  startTlLoop();
});
els.transcriptClose.addEventListener("click", () => {
  els.transcript.hidden = true;
  stopTlLoop();
});

// Tap a sentence to jump there (and re-engage following).
els.transcriptBody.addEventListener("click", (e) => {
  const cueEl = e.target.closest(".cue");
  if (!cueEl || !tl || tl.live) return;
  const idx = Array.prototype.indexOf.call(els.transcriptBody.children, cueEl);
  if (idx < 0) return;
  els.audio.currentTime = tl.cues[idx].start * tl.factor;
  tlFollow = true;
  els.followBtn.hidden = true;
  tlTick();
});

// A user scroll suspends auto-follow so the highlight doesn't fight the
// reader; the pill brings it back.
function suspendFollow() {
  if (!tlFollow || els.transcript.hidden) return;
  tlFollow = false;
  els.followBtn.hidden = false;
}
els.transcriptBody.addEventListener("touchstart", suspendFollow, { passive: true });
els.transcriptBody.addEventListener("wheel", suspendFollow, { passive: true });
els.transcriptBody.addEventListener("scroll", () => {
  // Smooth programmatic scrolls emit events too; only count human ones.
  if (Date.now() - tlScrollAt > 800) suspendFollow();
}, { passive: true });
els.followBtn.addEventListener("click", () => {
  tlFollow = true;
  els.followBtn.hidden = true;
  const el = els.transcriptBody.children[tl?.activeIdx];
  if (el) scrollToCue(el);
});

function play(id, title, hasTimeline = false) {
  stream = null; // picking a library item cancels any live stream
  playingId = id;
  els.player.hidden = false;
  els.playerTitle.textContent = title;
  setLiveMode(false);
  clearTranscript();
  if (hasTimeline) loadTimeline(id); // in parallel with audio load
  els.audio.src = `/api/library/${id}/audio`;
  const resumeAt = savedPosition(id);
  if (resumeAt) {
    els.audio.addEventListener("loadedmetadata", () => {
      if (playingId === id && !stream) {
        els.audio.currentTime = Math.min(resumeAt, (els.audio.duration || resumeAt) - 1);
      }
    }, { once: true });
  }
  els.audio.play().catch(() => {});
  setMediaSession(title);
  document.querySelectorAll(".lib-item").forEach((el) =>
    el.classList.toggle("playing", el.dataset.id === id));
}

function stopPlayer() {
  stream = null;
  playingId = null;
  els.audio.pause();
  els.audio.removeAttribute("src");
  els.player.hidden = true;
  clearTranscript();
}

/* ---------- boot ---------- */

els.audio.preservesPitch = true;
els.audio.webkitPreservesPitch = true; // older iOS
applyRate(rate);
updateCounts();
loadVoices();
loadLibrary();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
