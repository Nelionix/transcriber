"use strict";

/* Веб-интерфейс транскрибации: состояния, загрузка файла, запись с микрофона. */

const confidential = document.documentElement.dataset.private === "1";
const state = {
  status: "idle",
  result: null,
  initialSettings: false,
  recordingAttempt: 0,
  cancelling: false,
  maxBytes: Infinity,
  retries: 0,
  dirty: false,
  file: null,
  objectUrl: null,
  jobId: null,
  pollTimer: null,
  recordTimer: null,
  recorder: null,
  recorderStream: null,
  recordSeconds: 0,
  modelReady: false,
};

const elements = Object.fromEntries([...document.querySelectorAll("[id]")].map(el => [el.id, el]));
const audio = elements["preview-audio"];
let version = "v4";
let models = [];
let health;
let healthTimer;
let healthSequence = 0;
const choices = new Map();

function icon(name) {
  const svg = document.createElementNS(elements.waveform.namespaceURI, "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "/static/icons.svg#" + name);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  elements.theme.setAttribute("aria-label", theme === "dark" ? "Светлая тема" : "Тёмная тема");
}

const systemTheme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
if (!confidential) try { setTheme(localStorage.getItem("transcriber.theme") || systemTheme); }
catch { setTheme(systemTheme); }
elements.theme.onclick = () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  setTheme(theme);
  if (!confidential) try { localStorage.setItem("transcriber.theme", theme); } catch { /* Необязательно. */ }
};
if (["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) {
  elements.location.textContent = "Обработка на этом компьютере";
}

// Декоративная волна только в пустой области, не имитирует сигнал записи.
for (let i = -38; i <= 38; i++) {
  if (Math.abs(i) < 8) continue;
  const x = 270 + i * 7;
  const t = (38 - Math.abs(i)) / 30;
  const amplitude = 2 + (9 + 41 * Math.sin(i * 3.9) ** 2) * Math.sin(t * 3.08) ** 1.6;
  const bar = document.createElementNS(elements.waveform.namespaceURI, "path");
  bar.setAttribute("d", "M" + x + " " + (60 - amplitude) + "v" + (2 * amplitude));
  bar.setAttribute("opacity", .22 + .76 * t);
  elements.waveform.append(bar);
}

function showView(view) {
  const page = view === "history" ? elements.recent : elements[view];
  document.querySelectorAll(".view").forEach(el => { el.hidden = el !== page; });
  for (const tab of document.querySelectorAll("nav button")) {
    if (tab.dataset.view === (view === "result" ? "studio" : view)) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  elements.queue.hidden = !batch.length || !["result","studio"].includes(view);
  if (view === "models") refreshModels();
  if (view === "history") { renderHistory(); showLibrary(); }
  if (view !== "result") audio.pause();
  page.querySelector("h1").focus({preventScroll: true});
  document.title = "Transcriber · " + page.querySelector("h1").textContent;
  window.scrollTo(0, 0);
}

for (const tab of document.querySelectorAll("nav button")) {
  tab.onclick = () => {
    const view = tab.dataset.view;
    showView(view === "studio" && state.result ? "result" : view);
    setStatus("");
  };
}
elements["model-select"].onclick = () => {
  version = health?.model.id.split("-")[1] || version;
  if (health) choices.set(health.model.id, health.model.precision);
  showView("models");
};
elements.new.onclick = () => {
  if (!canLeave()) return;
  clearBatch();
  releaseFile();
  state.result = state.jobId = null;
  rememberActive(null);
  setState("idle");
  setStatus("");
  showView("studio");
};

function isBusy(name) {
  return ["processing", "recording", "permission"].includes(name);
}

function updateControls(name) {
  const busy = isBusy(name);
  for (const id of ["pick-btn", "record-btn", "speakers", "vad-select", "timestamps", "save", "resume",
    "model-select"]) elements[id].disabled = busy;
  elements.forget.disabled = busy || !recentJobs().length;
  document.querySelectorAll("nav button").forEach(button => { button.disabled = busy; });
  elements["transcribe-btn"].disabled = busy || elements.analyze.disabled || !state.file || !state.modelReady;
  elements["progress-block"].hidden = name !== "processing";
  elements["record-block"].hidden = name !== "recording";
  elements.empty.hidden = !!state.file || name === "recording";
  elements.preview.hidden = !state.file || name === "recording";
  elements.sound.hidden = !state.file || busy || name === "done";
  elements.capture.hidden = busy || name === "done";
  elements.benchmark.hidden = !state.file || busy || name === "done";
  elements["pick-btn"].querySelector("span").textContent = state.file ? "Заменить файл" : "Выбрать файл";
  elements.sources.hidden = ["permission", "recording", "processing"].includes(name);
  document.querySelector(".art").hidden = !!state.file || name === "recording";
  elements.pause.disabled = name !== "processing" || !state.jobId || state.cancelling;
  elements.cancel.disabled = name !== "processing" || !state.jobId || state.cancelling;
  updateSpeakersControls();
}

function releaseFile() {
  resetSound(true);
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  elements["player-slot"].append(audio);
  if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
  state.objectUrl = state.file = null;
}

function fileSize(bytes) {
  return bytes >= 1e6 ? (bytes / 1e6).toFixed(1).replace(".", ",") + " МБ"
    : Math.ceil(bytes / 1000) + " КБ";
}

function setState(name) {
  const previous = state.status;
  /* Выход из записи: останавливаем рекордер и всегда освобождаем дорожки микрофона. */
  if (previous === "recording" && name !== "recording") {
    if (state.recorder && state.recorder.state !== "inactive") {
      state.recorder.stop();
    }
    stopRecorderTracks();
  }
  /* Выход из обработки: снимаем отложенный опрос, чтобы он не показал чужой результат. */
  if (previous === "processing" && name !== "processing" && state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  if (name !== "processing") state.cancelling = false;
  state.status = name;
  document.body.dataset.state = name;
  updateControls(name);
}

function showError(message) {
  setStatus("");
  elements.error.textContent = message;
  elements.error.hidden = false;
  setState("error");
}

function hideError() {
  elements.error.hidden = true;
}

function setStatus(message) {
  elements.status.textContent = message;
}

function formatSeconds(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const minutes = String(Math.floor(total / 60)).padStart(2, "0");
  const secs = String(total % 60).padStart(2, "0");
  return `${minutes}:${secs}`;
}

function formatProgress(fraction) {
  const percent = String(Math.round(fraction * 100));
  return `${percent} %`;
}

/* ---------- выбор файла ---------- */

let batch = [];
let cursor = 0;
function clearBatch() {
  batch = [];
  cursor = 0;
  elements.queue.hidden = true;
  elements["queue-list"].replaceChildren();
}

function chooseFiles(list) {
  const files = Array.from(list || []);
  if (!files.length || !canLeave()) return;
  clearBatch();
  if (files.length === 1) return setFile(files[0]);
  elements.queue.hidden = false;
  batch = files.map(file => {
    const row = document.createElement("div");
    row.className = "row";
    const name = document.createElement("span");
    name.textContent = file.name;
    const label = document.createElement("span");
    const error = !file.size || file.size > state.maxBytes;
    label.textContent = error ? "Проверьте размер" : "В очереди";
    row.append(name, label);
    elements["queue-list"].append(row);
    return {file, label, error};
  });
  cursor = batch.findIndex(item => !item.error);
  setFile(files[Math.max(0,cursor)]);
}

function updateQueue(status) {
  const item = batch[cursor];
  if (item && !item.id && state.file === item.file) item.label.textContent = status;
}

function advanceBatch(result, error) {
  const item = batch[cursor];
  if (!item || item.file !== state.file || item.id) return false;
  updateQueue(error || "Готово");
  if (result) {
    item.result = result;
    item.id = state.jobId;
    sessionSet("recent", JSON.stringify([item.id, ...recentJobs()].slice(0,20)));
  }
  const next = batch.findIndex((entry,i) => i > cursor && !entry.error);
  if (next >= 0) {
    cursor = next;
    setState("ready");
    setFile(batch[next].file);
    startTranscribe(true);
    return true;
  }
  for (const ready of batch.filter(entry => entry.result)) {
    const open = document.createElement("button");
    open.textContent = "Открыть";
    open.onclick = () => {
      if (isBusy(state.status) || !canLeave()) return;
      setFile(ready.file);
      state.jobId = ready.id;
      rememberActive(ready.id);
      showResult(ready.result);
    };
    ready.label.replaceChildren(open);
  }
  return false;
}

function setFile(file) {
  /* Во время транскрибации смена файла запрещена: результат не должен подмениться. */
  if (state.status === "processing") {
    setStatus("Дождитесь окончания транскрибации");
    return;
  }
  releaseFile();
  elements["file-input"].value = "";
  if (!file.size || file.size > state.maxBytes) {
    showError(!file.size ? "Файл пуст" : "Файл превышает лимит сервера");
    elements.preview.hidden = true;
    state.file = null;
    updateControls("error");
    return;
  }
  elements["file-size"].textContent = fileSize(file.size);
  state.file = file;
  elements.metrics.replaceChildren();
  elements.reference.value = "";
  if (elements.benchmark.open) loadVariants();
  state.jobId = null;
  rememberActive(null);
  state.result = null;
  setStatus("");
  state.objectUrl = URL.createObjectURL(file);
  elements["preview-audio"].src = state.objectUrl;
  elements["file-name"].textContent = file.name;
  elements.preview.hidden = false;
  hideError();
  setState("ready");
}

function openPicker() {
  elements["file-input"].click();
}

/* ---------- запись с микрофона ---------- */

function pickRecorderMime() {
  const candidates = ["audio/webm;codecs=opus", "audio/mp4"];
  if (typeof MediaRecorder === "undefined") return "";
  return candidates.find((mime) => MediaRecorder.isTypeSupported(mime)) || "";
}

function startRecording() {
  if (isBusy(state.status)) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia
      || typeof MediaRecorder === "undefined") {
    showError("Запись с микрофона не поддерживается этим браузером.");
    return;
  }
  if (!canLeave()) return;
  clearBatch();
  const attempt = ++state.recordingAttempt;
  hideError();
  elements["preview-audio"].pause();
  setState("permission");
  setStatus("Ожидание доступа к микрофону…");
  captureSource().then((stream) => {
    if (attempt !== state.recordingAttempt || state.status !== "permission") {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    setStatus("");
    state.recorderStream = stream;
    startMonitor(stream);
    const mime = pickRecorderMime();
    state.recorder = mime ? new MediaRecorder(stream, { mimeType: mime })
      : new MediaRecorder(stream);
    const chunks = [];
    let byteCount = 0;
    state.recorder.ondataavailable = (event) => {
      if (attempt !== state.recordingAttempt) return;
      byteCount += event.data.size;
      if (byteCount > state.maxBytes) {
        ++state.recordingAttempt;
        chunks.length = 0;
        showError("Запись превышает лимит сервера. Запишите более короткий фрагмент.");
        return;
      }
      if (event.data.size > 0) { chunks.push(event.data); backupChunk(event.data); }
    };
    state.recorder.onerror = () => {
      ++state.recordingAttempt;
      stopRecorderTracks();
      showError("Запись прервана. Проверьте микрофон.");
    };
    state.recorder.onstop = () => {
      if (attempt !== state.recordingAttempt) return;
      stopRecorderTracks();
      const extension = mime && mime.includes("mp4") ? "m4a" : "webm";
      const stamp = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      const name = `запись-${stamp.getFullYear()}-${pad(stamp.getMonth() + 1)}-`
        + `${pad(stamp.getDate())}-${pad(stamp.getHours())}-${pad(stamp.getMinutes())}-`
        + `${pad(stamp.getSeconds())}.${extension}`;
      const blob = new Blob(chunks, { type: mime || state.recorder.mimeType });
      setFile(new File([blob], name, { type: blob.type }));
    };
    state.recorder.start(1000);
    state.recordSeconds = 0;
    elements["record-timer"].textContent = "00:00";
    elements.preview.hidden = true;
    hideError();
    setState("recording");
    state.recordTimer = setInterval(() => {
      state.recordSeconds += 1;
      elements["record-timer"].textContent = formatSeconds(state.recordSeconds);
    }, 1000);
  }).catch(() => {
    if (attempt !== state.recordingAttempt) return;
    const opened = !!state.recorderStream;
    stopRecorderTracks();
    state.recorder = null;
    setStatus("");
    showError(opened ? "Не удалось начать запись. Проверьте формат и устройство."
      : "Не удалось получить доступ к микрофону. Разрешите доступ в браузере и повторите.");
  });
}

function stopRecorderTracks() {
  endMonitor();
  if (state.recordTimer) {
    clearInterval(state.recordTimer);
    state.recordTimer = null;
  }
  if (state.recorderStream) {
    state.recorderStream.getTracks().forEach((track) => track.stop());
    state.recorderStream = null;
  }
}

function stopRecording() {
  if (state.status !== "recording") return;
  if (state.recorder && state.recorder.state !== "inactive") {
    state.recorder.stop();
  } else {
    stopRecorderTracks();
    setState("idle");
  }
}

/* Каталог. Загрузка на диск и выбор рабочей модели — разные операции. */
function updateSpeakersControls() {
  elements["count-row"].hidden = !elements.speakers.checked;
  elements["num-speakers"].disabled = isBusy(state.status) || !elements.speakers.checked;
}
elements.speakers.onchange = updateSpeakersControls;

function modelError(message) {
  if (elements["model-error"].textContent === (message || "")) return;
  elements["model-error"].hidden = !message;
  elements["model-error"].textContent = message || "";
}

function applyHealth(data) {
  if (Boolean(data.private) !== confidential) { state.modelReady=false; modelError("Режим сервера изменился. Обновите страницу."); return; }
  const previous = health;
  health = data;
  if (!state.initialSettings) {
    state.initialSettings = true;
    elements.policy.hidden = !data.offline;
    elements.policy.textContent = confidential ? "Приватный сеанс · Без сети, истории и автосохранения. Скачайте результат до закрытия страницы." : "Офлайн · Только локальные модели";
    if (confidential) {
      elements.save.checked = elements.resume.checked = false;
      elements.save.parentElement.hidden = elements.resume.parentElement.hidden = true;
      for (const id of ["keep","assistant","save-dictionary"]) elements[id].hidden = true;
      document.querySelector('[data-view="history"]').hidden = true;
    }
    const vad = elements["vad-select"];
    data.vad.options.forEach(opt => vad.add(new Option(opt.label, opt.id)));
    vad.value = data.vad.default;
    for (let count = 1; count <= data.speakers.max; count++) {
      elements["num-speakers"].add(new Option(String(count), String(count)));
    }
    if(data.encrypted_resume) elements["resume-note"].textContent="Контрольные точки защищены паролем сервера.";
    elements.speakers.checked = data.speakers.default;
    state.maxBytes = data.max_upload_bytes;
    elements.limit.textContent = "до " + state.maxBytes / 1024 ** 2 + " МиБ";
  }
  const {model, transfer} = data;
  state.modelReady = data.ready && !data.loading && !data.busy;
  const status = elements["model-status"];
  status.parentElement.classList.toggle("ready", state.modelReady);
  const label = data.loading ? "Подготовка…" : !data.ready ? "Нет модели"
    : data.busy ? "Сервер занят" : data.standby ? "Выгружена до запуска" : "Готова · "+(data.device || "cpu").toUpperCase();
  if (status.textContent !== label) status.textContent = label;
  elements["model-name"].textContent = model.label.split(" (")[0];
  elements.precision.textContent = model.precision.toUpperCase();
  elements.transfer.hidden = !transfer;
  if (transfer) {
    const bar = elements["transfer-progress"];
    const downloading = transfer.total && transfer.done < transfer.total;
    let message = (downloading ? "Загрузка " : "Проверка и подготовка ") + transfer.id
      + " · " + transfer.precision.toUpperCase();
    if (downloading) {
      bar.max = transfer.total;
      bar.value = transfer.done;
      message += " · " + fileSize(transfer.done) + " из " + fileSize(transfer.total);
    } else bar.removeAttribute("value");
    elements["transfer-text"].textContent = message;
  }
  modelError(data.model_error || (data.ready && data.speakers.default && !data.speakers.ready
    ? "Разделение говорящих недоступно. Проверьте журнал сервера." : ""));
  updateControls(state.status);
  if (!elements.models.hidden && (!previous || previous.busy !== data.busy
    || previous.model.label !== model.label || previous.loading !== data.loading)) refreshModels();
}

async function pollHealth() {
  clearTimeout(healthTimer);
  const sequence = ++healthSequence;
  try {
    const response = await fetch("/api/health");
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (sequence !== healthSequence) return;
    applyHealth(data);
  } catch {
    if (sequence !== healthSequence) return;
    state.modelReady = false;
    elements["model-status"].textContent = "Нет связи";
    elements["model-status"].parentElement.classList.remove("ready");
    modelError("Нет связи с сервером. Повторяем подключение…");
    updateControls(state.status);
  }
  healthTimer = setTimeout(pollHealth, health?.loading ? 700 : !state.modelReady ? 1500 : 8000);
}

async function refreshModels() {
  try {
    const response = await fetch("/api/models");
    if (!response.ok) throw new Error();
    models = await response.json();
    renderModels();
  } catch { modelError("Не удалось получить каталог. Откройте раздел ещё раз."); }
}

document.querySelectorAll("[data-version]").forEach(button => {
  button.onclick = () => {
    version = button.dataset.version;
    renderModels();
  };
});

function renderModels() {
  const list = elements["model-list"];
  const focused = list.contains(document.activeElement) ? document.activeElement.closest(".model-row")?.id : null;
  list.replaceChildren();
  document.querySelectorAll("[data-version]").forEach(button => {
    button.setAttribute("aria-pressed", String(version === button.dataset.version));
  });
  for (const item of models.filter(m => m.version === version)) {
    elements["weights-link"].href = item.source;
    const row = document.createElement("section");
    row.className = "model-row";
    row.id = item.id;
    const info = document.createElement("div");
    const title = document.createElement("h2");
    title.textContent = item.title;
    const description = document.createElement("p");
    description.textContent = item.description;
    info.append(title, description);
    const select = document.createElement("select");
    select.setAttribute("aria-label", "Точность " + item.title);
    const current = health?.model.id === item.id && health.ready;
    item.variants.forEach(v => select.add(new Option(v.precision.toUpperCase()
      + (v.installed ? " ✓" : ""), v.precision)));
    select.value = choices.get(item.id) || (current ? health.model.precision :
      item.variants.find(v => v.installed)?.precision || "fp32");
    const size = document.createElement("span");
    size.className = "size";
    const button = document.createElement("button");
    function refreshRow() {
      const variant = item.variants.find(v => v.precision === select.value);
      size.textContent = fileSize(variant.bytes);
      const active = current && health.model.precision === select.value && variant.installed;
      const label = active ? "Выбрана" : variant.installed ? "Выбрать" : "Скачать";
      button.disabled = active || !health || health.busy;
      button.className = active ? "active" : variant.installed ? "primary" : "";
      button.replaceChildren(icon(active ? "ok" : variant.installed ? "check" : "download"), label);
      button.setAttribute("aria-label", label + " " + item.title + " " + select.value.toUpperCase());
      button.onclick = () => prepareModel(item.id, variant.precision, variant.installed);
    }
    select.onchange = () => { choices.set(item.id, select.value); refreshRow(); };
    refreshRow();
    row.append(info, select, size, button);
    list.append(row);
    if (focused === item.id) select.focus({preventScroll: true});
  }
}

async function prepareModel(id, precision, activate) {
  document.getElementById(id).querySelector("select").focus({preventScroll: true});
  elements["model-list"].querySelectorAll("button").forEach(b => { b.disabled = true; });
  try {
    const response = await fetch("/api/models/" + id + "/" + precision + "?activate=" + activate,
      {method: "POST"});
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    await pollHealth();
    await refreshModels();
  } catch (error) {
    modelError(error.message || "Не удалось подготовить модель.");
    renderModels();
  }
}

/* ---------- транскрибация ---------- */

function startTranscribe(queued = false) {
  if (isBusy(state.status) || elements.analyze.disabled || !state.file || (!queued && !state.modelReady) || !canLeave()) return;
  state.retries = 0;
  state.result = null;
  rememberActive(null);
  hideError();
  state.jobId = null;
  elements["preview-audio"].pause();
  elements["progress-block"].hidden = false;
  elements.result.hidden = true;
  elements.progress.value = 0;
  elements.usage.textContent = "";
  elements.pause.textContent = "Пауза";
  setStatus("Отправка файла…");
  setState("processing");
  if (batch.length) updateQueue("Отправка…");

  const form = new FormData();
  form.append("file", state.file);
  form.append("model", health.model.id);
  form.append("precision", health.model.precision);
  resetSound(false);
  form.append("sound", JSON.stringify(soundOptions()));
  form.append("resume", String(elements.resume.checked));
  form.append("save", String(elements.save.checked));
  form.append("vad", elements["vad-select"].value);
  form.append("timestamps", elements.timestamps.checked ? "true" : "false");
  form.append("speakers", elements.speakers.checked ? "true" : "false");
  form.append("num_speakers", elements["num-speakers"].value);

  fetch("/api/transcriptions", { method: "POST", body: form }).then((response) => {
    if (!response.ok) {
      return response.json().then((body) => {
        let message = body && body.error ? body.error : "";
        if (response.status === 409 && !message) {
          message = "Предыдущая транскрибация еще не завершена. Дождитесь ее окончания.";
        }
        throw new Error(message || "Не удалось отправить файл. Проверьте, что сервер запущен, и повторите.");
      });
    }
    return response.json();
  }).then((body) => {
    if (state.status !== "processing") return;
    state.jobId = body.id;
    rememberActive(body.id);
    pollHealth();
    updateControls("processing");
    pollJob(body.id);
  }).catch((err) => {
    if (state.status !== "processing") return;
    if (advanceBatch(null, err.message || "Ошибка")) return;
    showError(err && err.message ? err.message : "Что-то пошло не так. Обновите страницу и повторите.");
  });
}

function pollJob(jobId) {
  /* Ответы чужого задания игнорируем: состояние страницы могло смениться. */
  if (state.jobId !== jobId || state.status !== "processing") return;
  fetch(`/api/transcriptions/${jobId}`).then((response) => {
    if (response.status === 404) {
      if (state.jobId === jobId) {
        rememberActive(null);
        removeFromHistory(jobId);
        if (advanceBatch(null, "Запись недоступна")) return;
        showError("Запись больше недоступна на сервере.");
      }
      return null;
    }
    if (!response.ok) throw new Error("Нет связи с сервером");
    return response.json();
  }).then((job) => {
    if (state.jobId !== jobId || state.status !== "processing") return;
    if (!job) return;
    state.retries = 0;
    elements.progress.value = job.progress;
    updateQueue(job.paused ? "Пауза" : formatProgress(job.progress));
    elements.pause.textContent = job.paused ? "Продолжить" : "Пауза";
    elements.pause.dataset.paused = String(!!job.paused);
    const metrics = ["CPU " + job.cpu + "%", "RAM " + job.ram_mib + " МиБ",
      "Блоков готово — " + job.blocks];
    if (job.reused) metrics.push("восстановлено — " + job.reused);
    if (job.eta_s != null && !job.paused) metrics.push("осталось ≈ " + formatSeconds(job.eta_s));
    elements.usage.textContent = metrics.join(" · ");
    if (confidential && ["done","cancelled","error"].includes(job.status)) fetch("/api/transcriptions/"+jobId,{method:"DELETE"}).catch(()=>{});
    if (job.status === "cancelled") {
      rememberActive(null);
      setState(state.file ? "ready" : "idle");
      pollHealth();
      updateQueue("Отменено");
      setStatus(batch.length ? "Обработка отменена. Очередь приостановлена." : "Обработка отменена");
      return;
    }
    if (job.status === "done") {
      if (!advanceBatch(job.result)) showResult(job.result);
      return;
    }
    if (job.status === "error") {
      rememberActive(null);
      if (advanceBatch(null,job.error || "Ошибка")) return;
      showError(job.error || "Не удалось расшифровать запись. Попробуйте другой формат файла или повторите.");
      return;
    }
    if (job.paused) setStatus("Пауза после текущего фрагмента");
    else if (job.status === "running") {
      setStatus(`Обработка записи… ${formatProgress(job.progress)}`);
    }
    state.pollTimer = setTimeout(() => pollJob(jobId), 500);
  }).catch(() => {
    if (state.jobId !== jobId || state.status !== "processing") return;
    state.retries += 1;
    setStatus("Связь прервалась. Повторяем запрос…");
    state.pollTimer = setTimeout(() => pollJob(jobId), Math.min(10000, 500 * 2 ** state.retries));
  });
}

function canLeave() {
  if (state.dirty && !window.confirm("Выйти без сохранения правок?")) return false;
  state.dirty = false;
  return true;
}

function sessionGet(key) {
  if (confidential) return null;
  try { return sessionStorage.getItem("transcriber." + key); } catch { return null; }
}

function sessionSet(key, value) {
  if (confidential) return;
  try {
    if (value) sessionStorage.setItem("transcriber." + key, value);
    else sessionStorage.removeItem("transcriber." + key);
  } catch { /* Storage is optional. */ }
}

function rememberActive(id) {
  sessionSet("active", id);
}

function recentJobs() {
  try {
    const ids = JSON.parse(sessionGet("recent") || "[]");
    return ids.filter((id) => typeof id === "string" && /^[\w-]+$/.test(id));
  } catch { return []; }
}

function renderHistory() {
  const ids = recentJobs();
  elements.forget.disabled = !ids.length;
  elements.history.replaceChildren();
  if (!ids.length) {
    const message = document.createElement("p");
    message.textContent = "В этой вкладке пока нет расшифровок.";
    elements.history.append(message);
  }
  for (const id of ids) {
    const entry = document.createElement("button");
    entry.className = "entry";
    const title = document.createElement("span");
    const time = document.createElement("time");
    title.textContent = "Получаем название…";
    entry.append(icon("wave"), title, time, icon("right"));
    entry.onclick = () => restore(id);
    const remove=document.createElement("button");
    remove.textContent="Удалить из памяти сервера";
    remove.onclick=async()=>{
      try {
        const res=await fetch("/api/transcriptions/"+id,{method:"DELETE"});
        if (!res.ok && res.status!==404) throw new Error();
        removeFromHistory(id);
        if(sessionGet("active")===id) rememberActive(null);
        renderHistory();
      } catch { setStatus("Не удалось удалить задание."); }
    };
    elements.history.append(entry,remove);
    fetch("/api/transcriptions/" + id).then(async response => {
      if (response.status === 404) {
        title.textContent = "Результат недоступен на сервере";
        entry.disabled = true;
        return;
      }
      if (!response.ok) throw new Error();
      const job = await response.json();
      title.textContent = job.result.title;
      time.dateTime = job.created_at;
      time.textContent = new Date(job.created_at).toLocaleString("ru-RU", {
        dateStyle: "medium", timeStyle: "short"
      }) + " · " + formatSeconds(job.result.duration_s);
    }).catch(() => { title.textContent = "Повторить запрос"; });
  }
}

function removeFromHistory(id) {
  sessionSet("recent", JSON.stringify(recentJobs().filter((item) => item !== id)));
}

async function restore(id) {
  if (!id || !/^[\w-]+$/.test(id) || isBusy(state.status) || !canLeave()) return;
  releaseFile();
  state.result = null;
  showView("studio");
  hideError();
  state.jobId = id;
  rememberActive(id);
  elements["progress-block"].hidden = false;
  elements.progress.value = 0;
  setState("processing");
  setStatus("Получаем результат…");
  try {
    const saved = await library("get", id);
    if (saved) return showResult(saved.doc);
  } catch { if (vaultLocked()) { setState("idle"); showView("history"); return; } }
  pollJob(id);
}

elements.forget.addEventListener("click", () => {
  sessionSet("recent", null);
  rememberActive(null);
  renderHistory();
  setStatus("Список вкладки очищен. Файлы на сервере сохранены.");
});

elements.resume.onchange = () => { elements["resume-note"].hidden = !elements.resume.checked; };
elements.pause.onclick = async () => {
  const id = state.jobId;
  if (!id || state.status !== "processing") return;
  const pause = elements.pause.dataset.paused !== "true";
  elements.pause.disabled = true;
  try {
    const response = await fetch("/api/transcriptions/" + id + "/pause?paused=" + pause, {method:"POST"});
    if (!response.ok) throw new Error();
    if (id === state.jobId) elements.pause.dataset.paused = String(pause);
  } catch { setStatus("Не удалось изменить состояние задания."); }
  finally { if (state.status === "processing" && id === state.jobId) elements.pause.disabled = false; }
};

elements.cancel.addEventListener("click", async () => {
  const id = state.jobId;
  if (!id || state.status !== "processing") return;
  state.cancelling = true;
  elements.cancel.disabled = true;
  try {
    const response = await fetch(`/api/transcriptions/${id}/cancel`, { method: "POST" });
    if (state.jobId !== id || state.status !== "processing") return;
    if (!response.ok) throw new Error();
    setStatus("Завершаем текущий фрагмент…");
  } catch {
    if (state.jobId !== id || state.status !== "processing") return;
    state.cancelling = false;
    elements.cancel.disabled = false;
    setStatus("Отменить не удалось. Проверяем состояние…");
  }
});

function showResult(result) {
  state.result = result;
  const ids = recentJobs();
  if (!result.masked && !ids.includes(state.jobId)) {
    sessionSet("recent", JSON.stringify([state.jobId, ...ids].slice(0, 20)));
  }
  elements.format.hidden = false;
  elements.editor.hidden = true;
  elements["download-btn"].hidden = false;
  elements.draft.value = result.rawDraft ?? result.markdown;
  state.dirty = false;
  updateLibraryButton();
  elements.extensions.hidden = false;
  elements.edit.querySelector("span").textContent = "Править Markdown";
  elements["result-title"].textContent = result.title;
  const container = elements["result-text"];
  container.hidden = false;
  container.replaceChildren();
  elements.export.hidden = true;
  elements.duration.textContent = formatSeconds(result.duration_s);
  elements["result-model"].textContent = result.model;
  if (state.file) elements["result-player"].append(audio);
  initEditor(result);
  const count = elements["speakers-count"];
  count.hidden = !result.num_speakers;
  count.textContent = result.num_speakers ? `Говорящих: ${result.num_speakers}` : "";
  elements.notice.hidden = !result.speakers_note;
  elements.notice.textContent = result.speakers_note || "";
  elements["saved-path"].textContent = result.saved_path
    ? `Сохранено в ${result.saved_path}` : "Без записи на диск. Скачайте результат до остановки сервера.";
  elements["download-btn"].href = "#";
  if (result.masked) elements["saved-path"].textContent = "Обезличенная копия. Проверьте её перед передачей другим людям.";
  showView("result");
  pollHealth();
  elements["progress-block"].hidden = true;
  setStatus(`Готово за ${Math.round(result.elapsed_s)} с`);
  setState("done");
}

elements.edit.addEventListener("click", () => {
  const edit = elements.editor.hidden;
  elements.extensions.hidden = edit;
  elements.format.hidden = edit;
  elements.editor.hidden = !edit;
  if (edit && editing) { editing = false; renderLines(); }
  elements["edit-tools"].hidden = edit;
  elements["name-fields"].hidden = true;
  elements["result-text"].hidden = edit;
  elements["download-btn"].hidden = edit;
  elements.export.hidden = !edit;
  elements.edit.querySelector("span").textContent = edit ? "К репликам" : "Править Markdown";
  if (edit) elements.draft.focus();
});
elements.draft.addEventListener("input", () => {
  state.dirty = state.result.rawDirty = true;
  state.result.rawDraft = elements.draft.value;
  autoSave();
});
elements.export.addEventListener("click", () => {
  const url = URL.createObjectURL(new Blob([elements.draft.value], { type: "text/markdown" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = state.result.title + "-правки.md";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  state.result.rawDirty = false;
  state.dirty = !!state.result.unsaved;
});

/* ---------- копирование ---------- */

function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => {
      setStatus("Скопировано");
    }).catch(() => copyFallback(text));
  } else {
    copyFallback(text);
  }
}

function copyFallback(text) {
  const area = document.createElement("textarea");
  area.value = text;
  area.className = "copy-fallback";
  document.body.appendChild(area);
  let copied = false;
  area.focus();
  area.select();
  try {
    copied = document.execCommand("copy");
  } catch (err) {
    copied = false;
  }
  document.body.removeChild(area);
  setStatus(copied ? "Скопировано" : "Не удалось скопировать. Выделите текст и скопируйте вручную.");
}

/* ---------- события ---------- */

elements["pick-btn"].addEventListener("click", (event) => {
  event.stopPropagation();
  if (isBusy(state.status)) return;
  openPicker();
});
elements["file-input"].addEventListener("change", () => {
  if (isBusy(state.status)) return;
  chooseFiles(elements["file-input"].files);
});
elements.dropzone.addEventListener("click", event => {
  if (!isBusy(state.status) && !state.file && !event.target.closest("button, input")) openPicker();
});
elements.dropzone.addEventListener("dragleave", (event) => {
  if (!elements.dropzone.contains(event.relatedTarget)) elements.dropzone.classList.remove("drag");
});
elements.dropzone.addEventListener("dragover", (event) => {
  if (!isBusy(state.status)) elements.dropzone.classList.add("drag");
  event.preventDefault();
});
elements.dropzone.addEventListener("drop", (event) => {
  elements.dropzone.classList.remove("drag");
  event.preventDefault();
  if (isBusy(state.status)) return;
  chooseFiles(event.dataTransfer?.files);
});

if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
  elements["record-btn"].addEventListener("click", (event) => {
    event.stopPropagation();
    startRecording();
  });
  elements["stop-btn"].addEventListener("click", stopRecording);
} else {
  elements["record-btn"].hidden = true;
}

elements["transcribe-btn"].addEventListener("click", () => startTranscribe());
elements["copy-btn"].addEventListener("click", () => {
  copyText(elements.editor.hidden ? state.result.text : elements.draft.value);
});

/* Уход со страницы: освобождаем микрофон и снимаем таймеры опроса. */
function releasePage() {
  clearTimeout(healthTimer);
  ++state.recordingAttempt;
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  if (state.recordTimer) {
    clearInterval(state.recordTimer);
    state.recordTimer = null;
  }
  stopRecorderTracks();
}
window.addEventListener("pagehide", releasePage);
window.addEventListener("beforeunload", (event) => {
  if (state.dirty || state.status === "recording" || (batch.length && state.status === "processing")) {
    event.preventDefault();
    event.returnValue = true;
  }
});
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  pollHealth();
  if (state.status === "processing" && state.jobId) pollJob(state.jobId);
  else if (isBusy(state.status)) setState("idle");
});

window.addEventListener("error", () => {
  showError("Что-то пошло не так. Обновите страницу и повторите.");
});

pollHealth();
updateControls("idle");
const initialJob = sessionGet("active");
if (initialJob) window.addEventListener("DOMContentLoaded", () => restore(initialJob));
