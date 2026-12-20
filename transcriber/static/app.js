"use strict";

/* Веб-интерфейс транскрибации: состояния, загрузка файла, запись с микрофона. */

const state = {
  status: "idle",
  result: null,
  initialSettings: false,
  recordingAttempt: 0,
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
  modelFailed: false,
};

const elements = {};
["recent", "history", "forget", "notice", "save", "cancel", "result-title",
  "editor", "draft", "edit", "export", "dropzone", "file-input", "pick-btn", "record-btn", "record-block", "record-timer",
  "stop-btn", "preview", "preview-audio", "file-name", "vad-select", "speakers",
  "num-speakers", "speakers-count", "timestamps",
  "model-status", "transcribe-btn", "progress-block", "progress", "status",
  "result", "result-text", "saved-path", "copy-btn", "download-btn", "error",
].forEach((id) => { elements[id] = document.getElementById(id); });

function isBusy(name) {
  return ["processing", "recording", "permission"].includes(name);
}

/* Управление доступностью элементов: в занятых состояниях блокируем ввод. */
function updateControls(name) {
  const busy = isBusy(name);
  elements["pick-btn"].disabled = busy;
  elements["record-btn"].disabled = busy;
  elements["transcribe-btn"].disabled = busy || !state.file || !state.modelReady;
  for (const id of ["speakers", "vad-select", "timestamps", "save", "history", "forget"]) {
    elements[id].disabled = busy;
  }
  updateSpeakersControls();
  elements.cancel.disabled = name !== "processing" || !state.jobId;
  const dropzone = elements.dropzone;
  if (busy) {
    dropzone.setAttribute("aria-disabled", "true");
    dropzone.setAttribute("tabindex", "-1");
  } else {
    dropzone.removeAttribute("aria-disabled");
    dropzone.setAttribute("tabindex", "0");
  }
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

function setFile(file) {
  /* Во время транскрибации смена файла запрещена: результат не должен подмениться. */
  if (state.status === "processing") {
    setStatus("Дождитесь окончания транскрибации");
    return;
  }
  if (state.objectUrl) {
    elements["preview-audio"].pause();
    URL.revokeObjectURL(state.objectUrl);
    state.objectUrl = null;
  }
  if (!file.size || file.size > state.maxBytes) {
    showError(!file.size ? "Файл пуст" : "Файл превышает лимит сервера");
    elements.preview.hidden = true;
    state.file = null;
    updateControls("error");
    return;
  }
  state.file = file;
  state.jobId = null;
  rememberActive(null);
  state.result = null;
  setStatus("");
  elements["file-input"].value = "";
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
  const attempt = ++state.recordingAttempt;
  hideError();
  elements["preview-audio"].pause();
  setState("permission");
  setStatus("Ожидание доступа к микрофону…");
  navigator.mediaDevices.getUserMedia({ audio: true }).then((stream) => {
    if (attempt !== state.recordingAttempt || state.status !== "permission") {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    setStatus("");
    state.recorderStream = stream;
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
      if (event.data.size > 0) chunks.push(event.data);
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

/* ---------- модель и настройки ---------- */

function applyHealth(data) {
  const select = elements["vad-select"];
  if (select.options.length === 0) {
    data.vad.options.forEach((option) => {
      const item = document.createElement("option");
      item.value = option.id;
      item.textContent = option.label;
      select.appendChild(item);
    });
    select.value = data.vad.default;
  }
  state.maxBytes = data.max_upload_bytes || Infinity;
  if (data.speakers && !state.initialSettings) {
    state.initialSettings = true;
    const speakers = elements["num-speakers"];
    for (let count = 11; count <= data.speakers.max; count++) {
      speakers.add(new Option(String(count), String(count)));
    }
    elements.speakers.checked = !!data.speakers.default;
    updateSpeakersControls();
  }
  const status = elements["model-status"];
  if (data.ready) {
    state.modelReady = true;
    status.textContent = "Модель готова";
    if (data.speakers?.default && data.speakers.ready === false) {
      status.textContent += ". Разделение говорящих недоступно";
    }
    updateControls(state.status);
    return true;
  }
  if (!data.loading && !data.ready) {
    state.modelFailed = true;
    status.textContent = "Сервер не готов. Проверьте FFmpeg, модели и журнал запуска, затем перезапустите сервер.";
    return true;
  }
  status.textContent = "Модель загружается…";
  return false;
}

/* Число говорящих доступно только при включенном распознавании говорящих. */
function updateSpeakersControls() {
  const on = elements.speakers.checked;
  elements["num-speakers"].disabled = isBusy(state.status) || !on;
}

elements.speakers.addEventListener("change", updateSpeakersControls);

function pollHealth() {
  fetch("/api/health").then((response) => response.json()).then((data) => {
    if (applyHealth(data)) return;
    setTimeout(pollHealth, 1000);
  }).catch(() => {
    setTimeout(pollHealth, 1000);
  });
}

/* ---------- транскрибация ---------- */

function startTranscribe() {
  if (isBusy(state.status) || !state.file || !state.modelReady || !canLeave()) return;
  state.retries = 0;
  state.result = null;
  rememberActive(null);
  hideError();
  state.jobId = null;
  elements["preview-audio"].pause();
  elements["progress-block"].hidden = false;
  elements.result.hidden = true;
  elements.progress.value = 0;
  setStatus("Отправка файла…");
  setState("processing");

  const form = new FormData();
  form.append("file", state.file);
  form.append("save", String(elements.save.checked));
  form.append("vad", elements["vad-select"].value);
  form.append("timestamps", elements.timestamps.checked ? "true" : "false");
  form.append("speakers", elements.speakers.checked ? "true" : "false");
  form.append("num_speakers", elements["num-speakers"].value);

  fetch("/api/transcriptions", { method: "POST", body: form }).then((response) => {
    if (!response.ok) {
      return response.json().then((body) => {
        let message = body && body.error ? body.error : "";
        if (response.status === 409) {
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
    updateControls("processing");
    pollJob(body.id);
  }).catch((err) => {
    if (state.status !== "processing") return;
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
    if (job.status === "cancelled") {
      rememberActive(null);
      setState(state.file ? "ready" : "idle");
      setStatus("Обработка отменена");
      return;
    }
    if (job.status === "done") {
      showResult(job.result);
      return;
    }
    if (job.status === "error") {
      rememberActive(null);
      showError(job.error || "Не удалось расшифровать запись. Попробуйте другой формат файла или повторите.");
      return;
    }
    if (job.status === "running" && job.progress > 0.02) {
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
  try { return sessionStorage.getItem("transcriber." + key); } catch { return null; }
}

function sessionSet(key, value) {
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
  elements.recent.hidden = !ids.length;
  elements.history.replaceChildren(new Option("Открыть расшифровку", ""));
  ids.forEach((id, i) => {
    elements.history.add(new Option(`Запись ${ids.length - i} · ${id.slice(0, 6)}`, id));
  });
}

function removeFromHistory(id) {
  sessionSet("recent", JSON.stringify(recentJobs().filter((item) => item !== id)));
  renderHistory();
}

function restore(id) {
  if (!id || !/^[\w-]+$/.test(id) || isBusy(state.status) || !canLeave()) return;
  if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
  state.file = state.objectUrl = state.result = null;
  elements["preview-audio"].removeAttribute("src");
  elements.preview.hidden = true;
  hideError();
  state.jobId = id;
  rememberActive(id);
  elements["progress-block"].hidden = false;
  elements.progress.value = 0;
  setState("processing");
  setStatus("Получаем результат…");
  pollJob(id);
}

elements.history.addEventListener("change", () => restore(elements.history.value));
elements.forget.addEventListener("click", () => {
  sessionSet("recent", null);
  rememberActive(null);
  renderHistory();
  setStatus("Список вкладки очищен. Файлы на сервере сохранены.");
});

elements.cancel.addEventListener("click", async () => {
  const id = state.jobId;
  if (!id || state.status !== "processing") return;
  elements.cancel.disabled = true;
  try {
    const response = await fetch(`/api/transcriptions/${id}/cancel`, { method: "POST" });
    if (state.jobId !== id || state.status !== "processing") return;
    if (!response.ok) throw new Error();
    setStatus("Завершаем текущий фрагмент…");
  } catch {
    if (state.jobId !== id || state.status !== "processing") return;
    elements.cancel.disabled = false;
    setStatus("Отменить не удалось. Проверяем состояние…");
  }
});

function showResult(result) {
  state.result = result;
  const ids = recentJobs();
  if (!ids.includes(state.jobId)) {
    sessionSet("recent", JSON.stringify([state.jobId, ...ids].slice(0, 20)));
  }
  renderHistory();
  elements.editor.hidden = true;
  elements["download-btn"].hidden = false;
  elements.draft.value = result.markdown;
  elements.edit.textContent = "Править Markdown";
  elements["result-title"].textContent = result.title;
  const container = elements["result-text"];
  container.hidden = false;
  container.replaceChildren();
  const lines = result.text.split(/\n\n+/);
  lines.forEach((line, index) => {
    if (!line.trim()) return;
    const item = document.createElement("p");
    const start = result.paragraphs?.[index]?.start;
    if (state.file && Number.isFinite(start)) {
      const seek = document.createElement("button");
      seek.type = "button";
      seek.textContent = formatSeconds(start);
      seek.className = "seek";
      seek.setAttribute("aria-label", "Слушать с " + seek.textContent);
      seek.addEventListener("click", () => {
        const player = elements["preview-audio"];
        player.currentTime = start;
        player.play().catch(() => setStatus("Не удалось воспроизвести запись в браузере."));
      });
      item.append(seek);
      line = line.replace(/^\[\d+:\d\d:\d\d\] /, "");
    }
    item.append(document.createTextNode(line));
    container.appendChild(item);
  });
  const count = elements["speakers-count"];
  count.hidden = !result.num_speakers;
  count.textContent = result.num_speakers ? `Говорящих: ${result.num_speakers}` : "";
  elements.notice.hidden = !result.speakers_note;
  elements.notice.textContent = result.speakers_note || "";
  elements["saved-path"].textContent = result.saved_path
    ? `Сохранено в ${result.saved_path}` : "Без записи на диск. Скачайте результат до остановки сервера.";
  elements["download-btn"].href = `/api/transcriptions/${state.jobId}/download`;
  elements.result.hidden = false;
  elements["progress-block"].hidden = true;
  setStatus(`Готово за ${Math.round(result.elapsed_s)} с`);
  setState("done");
}

elements.edit.addEventListener("click", () => {
  const edit = elements.editor.hidden;
  elements.editor.hidden = !edit;
  elements["result-text"].hidden = edit;
  elements["download-btn"].hidden = edit;
  elements.edit.textContent = edit ? "К оригиналу" : "Править Markdown";
  if (edit) elements.draft.focus();
});
elements.draft.addEventListener("input", () => {
  state.dirty = elements.draft.value !== state.result.markdown;
});
elements.export.addEventListener("click", () => {
  const url = URL.createObjectURL(new Blob([elements.draft.value], { type: "text/markdown" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = state.result.title + "-правки.md";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  state.dirty = false;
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

elements.dropzone.addEventListener("click", (event) => {
  if (event.target === elements["file-input"]) return;
  if (isBusy(state.status)) return;
  openPicker();
});
elements.dropzone.addEventListener("keydown", (event) => {
  if (event.target !== elements.dropzone) return;
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    if (isBusy(state.status)) return;
    openPicker();
  }
});
elements["pick-btn"].addEventListener("click", (event) => {
  event.stopPropagation();
  if (isBusy(state.status)) return;
  openPicker();
});
elements["file-input"].addEventListener("change", () => {
  if (isBusy(state.status)) return;
  const file = elements["file-input"].files[0];
  if (file && canLeave()) setFile(file);
});
elements.dropzone.addEventListener("dragover", (event) => {
  event.preventDefault();
});
elements.dropzone.addEventListener("drop", (event) => {
  event.preventDefault();
  if (isBusy(state.status)) return;
  const file = event.dataTransfer && event.dataTransfer.files[0];
  if (file && canLeave()) setFile(file);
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

elements["transcribe-btn"].addEventListener("click", startTranscribe);
elements["copy-btn"].addEventListener("click", () => {
  copyText(elements.editor.hidden ? state.result.text : elements.draft.value);
});

/* Уход со страницы: освобождаем микрофон и снимаем таймеры опроса. */
function releasePage() {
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
  if (state.dirty || state.status === "recording") {
    event.preventDefault();
    event.returnValue = true;
  }
});
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  if (state.status === "processing" && state.jobId) pollJob(state.jobId);
  else if (isBusy(state.status)) setState("idle");
});

window.addEventListener("error", () => {
  showError("Что-то пошло не так. Обновите страницу и повторите.");
});

pollHealth();
updateControls("idle");
renderHistory();
const initialJob = sessionGet("active");
if (initialJob) restore(initialJob);
