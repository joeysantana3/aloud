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
};

const METER_BARS = 28;
let playingId = null;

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
    const res = await fetch("/api/voices");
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
  } catch {
    setTimeout(loadVoices, 3000);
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

  els.generate.disabled = true;
  els.progress.hidden = false;
  els.meter.classList.add("running");
  buildMeter();
  setProgressLabel("Sending…");

  try {
    const res = await fetch("/api/jobs", { method: "POST", body: form });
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
    const res = await fetch(`/api/jobs/${id}`);
    if (!res.ok) throw new Error("Lost track of the job");
    const job = await res.json();
    if (job.status === "error") throw new Error(job.error || "Generation failed");
    if (job.status === "done") {
      paintMeter(1);
      setProgressLabel(`Done — ${fmtDuration(job.duration)} of audio`);
      await loadLibrary();
      play(id, job.title);
      return;
    }
    paintMeter(job.progress);
    setProgressLabel(job.status === "queued" ? "Waiting in line…"
      : `Reading… ${Math.round(job.progress * 100)}%`);
    await new Promise((r) => setTimeout(r, 1000));
  }
}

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
  const res = await fetch("/api/library");
  const { items } = await res.json();
  els.libEmpty.hidden = items.length > 0;
  els.libList.replaceChildren(...items.map(renderItem));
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
  playBtn.addEventListener("click", () => play(item.id, item.title));

  const main = document.createElement("div");
  main.className = "lib-main";
  const title = document.createElement("div");
  title.className = "lib-title";
  title.textContent = item.title;
  const meta = document.createElement("div");
  meta.className = "lib-meta";
  meta.textContent = `${fmtDuration(item.duration)} · ${item.voice} · ${fmtDate(item.created_at)}`;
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
    if (playingId === item.id) stopPlayer();
    loadLibrary();
  });
  actions.append(dl, del);

  li.append(playBtn, main, actions);
  return li;
}

/* ---------- player ---------- */

function play(id, title) {
  playingId = id;
  els.player.hidden = false;
  els.playerTitle.textContent = title;
  els.audio.src = `/api/library/${id}/audio`;
  els.audio.play().catch(() => {});
  document.querySelectorAll(".lib-item").forEach((el) =>
    el.classList.toggle("playing", el.dataset.id === id));
}

function stopPlayer() {
  playingId = null;
  els.audio.pause();
  els.audio.removeAttribute("src");
  els.player.hidden = true;
}

/* ---------- boot ---------- */

updateCounts();
loadVoices();
loadLibrary();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
