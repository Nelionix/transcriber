"use strict";

const ui = elements;
const signal = ui.signal;
let selection = null;
let stopAt = null;
let dragStart = null;
let editing = false;
let activeLine;
let activeWord;

function wordText(words) {
  return words.map((w,i) => (i && !w.join ? " " : "") + w.text).join("");
}

function speakerName(p) {
  const doc = state.result;
  if (!(doc.num_speakers > 1) && !p.manualSpeaker) return "";
  return doc.names[p.speaker]?.trim() || (p.speaker ? "Говорящий " + p.speaker : "Говорящий не определён");
}

function stamp(seconds) {
  const n = Math.floor(seconds);
  return [Math.floor(n / 3600), Math.floor(n / 60) % 60, n % 60]
    .map(x => String(x).padStart(2, "0")).join(":");
}

function lines(markdown, times = state.result.timestamps) {
  return state.result.paragraphs.map(p => {
    const name = speakerName(p);
    const label = !name ? "" : markdown ? "**" + name + ":** " : name + ": ";
    return (times ? "[" + stamp(p.start) + "] " : "") + label + p.text;
  });
}

function documentChanged(label = "Правка текста", group = null) {
  const doc = state.result;
  resetAssistant();
  resetReview();
  ui["learned-rules"].replaceChildren();
  revisionChanged(label, group);
  doc.changed = doc.unsaved = state.dirty = true;
  doc.text = lines(false).join("\n\n");
  doc.markdown = "# " + doc.title + "\n\n" + lines(true).join("\n\n") + "\n";
  if (doc.rawDraft == null) ui.draft.value = doc.markdown;
  ui["edit-state"].textContent = "Есть правки · Ctrl+S для скачивания";
  autoSave();
}

function saveBlob(data, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(data instanceof Blob ? data : new Blob([data]));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

async function postJSON(path, data) {
  const response = await fetch(path, {method: "POST",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)});
  if (!response.ok) throw new Error((await response.json()).error || "Ошибка запроса");
  return response;
}

function exportDocument(fmt) {
  const {title, timestamps, paragraphs} = state.result;
  return {title, timestamps, paragraphs: paragraphs.map(p => ({
    start: p.start, end: p.end, text: p.text, speaker: speakerName(p),
    words: ["json","srt","vtt"].includes(fmt) ? p.words : undefined,
    comment: fmt === "json" ? p.comment : undefined,
    bookmark: fmt === "json" ? p.bookmark : undefined
  }))};
}

ui["download-btn"].onclick = async event => {
  event.preventDefault();
  const fmt = ui.format.value;
  const doc = state.result;
  if (fmt === "pdf") {
    editing = false;
    renderLines();
    window.print();
    return;
  }
  try {
    const snapshot = doc.markdown;
    const version = doc.versions[doc.versionIndex];
    const data = fmt === "md" ? snapshot : await (await postJSON("/api/export/" + fmt, exportDocument(fmt))).blob();
    saveBlob(data, doc.title + "." + fmt);
    if (doc !== state.result || snapshot !== doc.markdown || version !== doc.versions[doc.versionIndex]) return;
  } catch (error) {
    setStatus("Не удалось скачать документ. " + error.message);
    return;
  }
  const annotations = fmt !== "json" && !doc.stored && doc.paragraphs.some(p => p.bookmark || p.comment);
  doc.unsaved = annotations;
  state.dirty = !!doc.rawDirty || annotations;
  if (annotations) ui["edit-state"].textContent = "Для сохранения заметок скачайте JSON или добавьте документ в библиотеку.";
};

function playFrom(start, end = null) {
  if (!state.file) return;
  stopAt = end;
  audio.currentTime = start;
  audio.play().catch(() => setStatus("Браузер не смог воспроизвести эту запись."));
}

function renderLines() {
  const doc = state.result;
  const container = ui["result-text"];
  ui["cue-tools"].hidden = true;
  container.replaceChildren();
  ui["inline-edit"].setAttribute("aria-pressed", String(editing));
  ui["inline-edit"].textContent = editing ? "Готово" : "Править реплики";
  for (const [i,p] of doc.paragraphs.entries()) {
    const line = document.createElement("p");
    const seek = document.createElement(state.file ? "button" : "time");
    seek.className = state.file ? "seek" : "timestamp";
    seek.textContent = formatSeconds(p.start);
    if (state.file) {
      seek.setAttribute("aria-label", "Слушать с " + seek.textContent);
      seek.onclick = () => { selectCue(i); playFrom(p.start); };
    }
    const body = document.createElement("span");
    const name = speakerName(p);
    if (name) {
      const label = document.createElement("strong");
      label.dataset.voice = String(p.speaker % 6);
      label.textContent = name;
      body.append(label);
    }
    if (editing) {
      const input = document.createElement("textarea");
      input.rows = Math.max(2, Math.ceil(p.text.length / 65));
      input.value = p.text;
      input.setAttribute("aria-label", "Реплика " + stamp(p.start));
      input.oninput = () => {
        setCueText(p, input.value);
        documentChanged("Текст реплики", input);
        decorateCue(line, p);
      };
      input.onfocus = () => selectCue(i);
      body.append(input);
    } else if (p.words?.length && wordText(p.words) === p.text) {
      p.words.forEach((word, i) => {
        const span = document.createElement("span");
        span.className = "word";
        if (uncertainWord(word)) {
          span.classList.add("low-score");
          span.title = "Низкая оценка модели. Проверьте на слух.";
        }
        span.textContent = word.text;
        if (state.file) span.onclick = () => playFrom(word.start);
        if (i && !word.join) body.append(" ");
        body.append(span);
      });
    } else body.append(p.text);
    if (!editing) addAlternative(p, body);
    line.append(seek, body);
    decorateCue(line,p);
    line.onclick = event => { if (!event.target.closest("button,select,input")) selectCue(i); };
    container.append(line);
  }
  if (!doc.paragraphs.length) container.textContent = doc.text;
  renderConversation(doc);
  syncStudio();
  highlight();
}

function initEditor(doc) {
  editing = false;
  doc.names ||= {};
  // Older documents retained word times but not the no-space marker.
  for (const p of doc.paragraphs) {
    if (!p.words?.length || p.words[0].join !== undefined) continue;
    let pos = 0;
    for (const w of p.words) {
      w.join = pos > 0 && p.text.startsWith(w.text,pos);
      pos += w.text.length + (pos && !w.join ? 1 : 0);
    }
  }
  ui["learned-rules"].replaceChildren();
  initStudio(doc);
  initComparison(doc);
  resetAssistant();
  ui.assistant.open = false;
  resetReview();
  ui["mask-rules"].value = "";
  ui.privacy.open = false;
  ui["edit-state"].textContent = "";
  setupNames(doc);
  ui.listening.hidden = !state.file;
  ui.relink.hidden = !!state.file || !!doc.masked;
  audio.playbackRate = Number(ui.speed.value);
  stopAt = dragStart = null;
  selectRange(null);
  renderLines();
}

function setupNames(doc) {
  ui["speakers-count"].hidden = !doc.num_speakers;
  ui["speakers-count"].textContent = doc.num_speakers ? "Говорящих — " + doc.num_speakers : "";
  ui["name-fields"].replaceChildren();
  ui["name-fields"].hidden = true;
  ui["edit-tools"].hidden = false;
  ui.names.hidden = !(doc.num_speakers > 1 || doc.paragraphs.some(p => p.manualSpeaker));
  ui["inline-edit"].disabled = !doc.paragraphs.length;
  for (let n = 1; n <= doc.num_speakers; n++) {
    const input = document.createElement("input");
    input.value = doc.names[n] || "";
    input.maxLength = 80;
    const label = document.createElement("label");
    label.append("Говорящий " + n, input);
    input.oninput = () => {
      doc.names[n] = input.value;
      documentChanged("Имя говорящего", input);
      renderLines();
    };
    ui["name-fields"].append(label);
  }
}

ui["inline-edit"].onclick = () => { editing = !editing; renderLines(); };
ui.names.onclick = () => { ui["name-fields"].hidden = !ui["name-fields"].hidden; };
ui["link-file"].onchange = event => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  state.file = file;
  state.objectUrl = URL.createObjectURL(file);
  audio.src = state.objectUrl;
  ui["result-player"].append(audio);
  initEditor(state.result);
};
ui.speed.onchange = () => { audio.playbackRate = Number(ui.speed.value); };

function draw() {
  const peaks = state.result?.peaks;
  if (!peaks?.length || !signal.clientWidth) return;
  const w = signal.width = Math.round(signal.clientWidth * devicePixelRatio);
  const h = signal.height = Math.round(signal.clientHeight * devicePixelRatio);
  const ctx = signal.getContext("2d");
  const color = key => getComputedStyle(signal).getPropertyValue("--" + key);
  const scale = w / state.result.duration_s;
  if (selection) {
    ctx.fillStyle = color("tint");
    ctx.fillRect(selection[0] * scale, 0, (selection[1] - selection[0]) * scale, h);
  }
  const elapsed = audio.currentTime * scale;
  const step = Math.max(3 * devicePixelRatio, w / peaks.length);
  const accent = color("accent"), wave = color("wave");
  for (let x = 0; x < w; x += step) {
    const start = Math.floor(x * peaks.length / w);
    const end = Math.ceil((x + step) * peaks.length / w);
    const height = Math.max(2, Math.sqrt(Math.min(1, Math.max(...peaks.slice(start, end)))) * h);
    ctx.fillStyle = x < elapsed ? accent : wave;
    ctx.fillRect(x, (h - height) / 2, step * .7, height);
  }
  ctx.fillStyle = color("ink");
  ctx.fillRect(elapsed, 0, 2 * devicePixelRatio, h);
  drawHandles(ctx, scale, h, color("ink"));
}

function selectRange(range) {
  selection = range;
  ui.scope.options[1].disabled = !range;
  if (range) ui.scope.value = "selection";
  else if (ui.scope.value === "selection") ui.scope.value = "all";
  ui.fragment.hidden = ui.unselect.hidden = !range;
  if (range) ui.fragment.textContent = "Слушать " + range.map(formatSeconds).join(" – ");
  draw();
}
function position(event) {
  const box = signal.getBoundingClientRect();
  return Math.max(0, Math.min(1, (event.clientX - box.left) / box.width)) * state.result.duration_s;
}
signal.onpointerdown = event => {
  signal.setPointerCapture(event.pointerId);
  if (!grabHandle(event)) dragStart = position(event);
};
signal.onpointermove = event => {
  if (moving) return moveHandle(event);
  if (dragStart != null) selectRange([dragStart, position(event)].sort((a,b) => a-b));
};
signal.onpointerup = event => {
  if (moving) return finishHandle(event);
  if (dragStart == null) return;
  const end = position(event);
  if (Math.abs(end - dragStart) < .15) {
    selectRange(null);
    playFrom(end);
  } else selectRange([dragStart, end].sort((a,b) => a-b));
  dragStart = null;
};
signal.onpointercancel = () => {
  if (moving) showTimes(currentCue());
  moving = null;
  dragStart = null;
  selectRange(null);
};
ui.fragment.onclick = () => playFrom(...selection);
ui.unselect.onclick = () => { stopAt = null; selectRange(null); };
new ResizeObserver(draw).observe(signal);
ui.theme.addEventListener("click", draw);

function highlight() {
  if (!state.result || !state.file) return;
  const t = audio.currentTime;
  const i = state.result.paragraphs.findIndex(p => p.start <= t && t < p.end);
  const line = ui["result-text"].children[i];
  const words = state.result.paragraphs[i]?.words || [];
  const index = words.findIndex((w, j) => w.start <= t && t < (words[j + 1]?.start ?? w.end));
  const word = index < 0 ? null : line?.querySelectorAll(".word")[index];
  if (activeLine !== line) {
    activeLine?.classList.remove("current");
    line?.classList.add("current");
    activeLine = line;
  }
  if (activeWord !== word) {
    activeWord?.classList.remove("current");
    word?.classList.add("current");
    activeWord = word;
  }
}
let animation;
function tick() {
  if (stopAt != null && audio.currentTime >= stopAt) {
    audio.pause();
    audio.currentTime = stopAt;
    stopAt = null;
  }
  highlight();
  if (!audio.paused && state.result) animation = requestAnimationFrame(tick);
}
audio.addEventListener("play", () => { cancelAnimationFrame(animation); tick(); });
audio.addEventListener("timeupdate", () => { draw(); highlight(); });
document.addEventListener("keydown", event => {
  if (ui.result.hidden || !state.result || event.altKey || document.querySelector("dialog[open]")) return;
  if ((event.ctrlKey || event.metaKey) && event.code === "KeyS") {
    event.preventDefault();
    (ui.editor.hidden ? ui["download-btn"] : ui.export).click();
    return;
  }
  if (!state.file || event.target.closest("input,textarea,select,button,a,audio,summary")) return;
  if (event.code === "Space") {
    event.preventDefault();
    if (audio.paused) playFrom(audio.currentTime);
    else audio.pause();
  } else if (["ArrowLeft","ArrowRight"].includes(event.code)) {
    event.preventDefault();
    stopAt = null;
    audio.currentTime = Math.max(0, audio.currentTime + (event.code === "ArrowLeft" ? -5 : 5));
  }
});
