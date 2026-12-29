"use strict";

let cue = 0;
let moving = null;
let typing = null;
let proofCursor = -1;
const cuePanel = ui["cue-tools"];
const cues = () => state.result.paragraphs;
const currentCue = () => cues()[cue];
const rowAt = i => ui["result-text"].children[i];

// Words are immutable. Revisions share word arrays until that line changes.
function snapshot(label) {
  const {names, num_speakers, paragraphs} = state.result;
  return {label, date:Date.now(), cue, names:{...names}, num_speakers, paragraphs:paragraphs.map(p => ({...p}))};
}

function initStudio(doc) {
  moving = typing = null;
  if (doc.channel_mode) for (const p of doc.paragraphs) p.channel ??= p.speaker;
  cue = 0;
  proofCursor = -1;
  doc.versions ||= [snapshot("Исходный текст")];
  doc.versionIndex ??= 0;
  ui["proof-nav"].hidden = true;
  for (const id of ["proof","cleanup","versions"]) {
    ui[id].open = false;
    ui[id].hidden = !doc.paragraphs.length;
  }
  ui["proof-mode"].value = "issues";
  ui.find.value = ui.substitute.value = "";
  clearChanges();
}

function revisionChanged(label, group) {
  const doc = state.result;
  clearChanges();
  if (label) {
    const coalesce = group && typing?.group === group && typing.cue === cue && Date.now() - typing.time < 1200;
    doc.versions.splice(doc.versionIndex + (coalesce ? 0 : 1));
    doc.versions.push(snapshot(label));
    if (doc.versions.length > 30) doc.versions.splice(1,1);
    doc.versionIndex = doc.versions.length - 1;
    typing = group ? {group, cue, time:Date.now()} : null;
  }
  refreshHistory();
  updateProof();
}

function refreshHistory() {
  const {versions, versionIndex} = state.result;
  ui.undo.disabled = !versionIndex;
  ui.redo.disabled = versionIndex >= versions.length-1;
  ui.snapshots.replaceChildren(...versions.map((v,i) =>
    new Option((i+1) + " · " + new Date(v.date).toLocaleTimeString("ru-RU") + " · " + v.label, String(i))));
  ui.snapshots.value = String(versionIndex);
  ui.restore.disabled = true;
}

function restoreRevision(i, asCopy = false) {
  const doc = state.result;
  const version = doc.versions[i];
  if (!version || i === doc.versionIndex) return;
  if (!asCopy) doc.versionIndex = i;
  typing = moving = null;
  cue = version.cue;
  doc.names = {...version.names};
  doc.num_speakers = version.num_speakers;
  doc.paragraphs = version.paragraphs.map(p => ({...p}));
  rebuild(asCopy ? "Восстановление версии" : null);
}
ui.snapshots.onchange = () => { ui.restore.disabled = Number(ui.snapshots.value) === state.result.versionIndex; };
ui.restore.onclick = () => restoreRevision(Number(ui.snapshots.value),true);
ui.undo.onclick = () => restoreRevision(state.result.versionIndex - 1);
ui.redo.onclick = () => restoreRevision(state.result.versionIndex + 1);
document.addEventListener("keydown", event => {
  if (!state.result || ui.result.hidden || !ui.editor.hidden || !(event.ctrlKey || event.metaKey)
      || event.altKey || event.isComposing || document.querySelector("dialog[open]")) return;
  if (event.target.closest("input,textarea") && !event.target.closest("#result-text,#name-fields")) return;
  if (event.code === "KeyZ" || event.code === "KeyY") {
    event.preventDefault();
    (event.shiftKey || event.code === "KeyY" ? ui.redo : ui.undo).click();
  }
});

function rebuild(label) {
  initComparison(state.result);
  setupNames(state.result);
  selectRange(null);
  documentChanged(label);
  renderLines();
}

function syncStudio() {
  refreshHistory();
  selectCue(Math.max(0,Math.min(cue,cues().length-1)));
  updateProof();
}

function selectCue(i) {
  rowAt(cue)?.classList.remove("selected-cue");
  rowAt(cue)?.classList.remove("inspecting");
  ui["proof-nav"].hidden = true;
  if (i !== cue) typing = null;
  cue = i;
  const p = currentCue();
  const row = rowAt(i);
  const active = editing && !!p;
  ui["wave-info"].hidden = !active || !state.file;
  cuePanel.hidden = !active;
  if (ui.proof.open) updateProof();
  if (active) {
    row.classList.add("selected-cue");
    const body = row.lastElementChild;
    if (cuePanel.parentElement !== body) body.append(cuePanel);
    ui.voice.replaceChildren(new Option("Не определён",""));
    const count = state.result.num_speakers || 1;
    for (let n=1; n<=Math.min(count+1,20); n++) {
      const title = state.result.names[n] || "Говорящий " + n;
      ui.voice.add(new Option(title,String(n)));
    }
    ui.voice.value = String(p.speaker || "");
    ui.merge.disabled = i === cues().length-1;
    ui["wave-edit"].hidden = !state.file || !state.result.peaks?.length;
    ui["cue-message"].textContent = "";
    ui.bookmark.setAttribute("aria-pressed", String(!!p.bookmark));
    ui.comment.value = p.comment || "";
    showTimes(p);
  }
  draw();
}

function focusCue(i, edit = false) {
  if (edit && !editing) { editing = true; renderLines(); }
  selectCue(i);
  const row = rowAt(i);
  row?.scrollIntoView({block:"center"});
  if (editing) row?.querySelector("textarea")?.focus({preventScroll:true});
  else if (row) {
    row.tabIndex = -1;
    row.focus({preventScroll:true});
  }
}

ui.voice.onchange = () => {
  const doc = state.result, p = currentCue();
  p.speaker = Number(ui.voice.value) || null;
  p.manualSpeaker = true;
  doc.num_speakers = Math.max(1,doc.num_speakers || 0,p.speaker || 0);
  p.checked = false;
  setupNames(doc);
  documentChanged("Смена говорящего");
  renderLines();
};

ui.bookmark.onclick = () => {
  const p = currentCue();
  p.bookmark = !p.bookmark;
  ui.bookmark.setAttribute("aria-pressed", String(p.bookmark));
  decorateCue(rowAt(cue),p);
  documentChanged("Закладка");
};
ui.comment.oninput = () => {
  const p = currentCue();
  p.comment = ui.comment.value;
  decorateCue(rowAt(cue),p);
  documentChanged("Комментарий", ui.comment);
};

ui.split.onclick = () => {
  const p = currentCue();
  let at = rowAt(cue).querySelector("textarea").selectionStart;
  let boundary = 0;
  const joined = p.words?.some((w,i) => {
    if (i && w.join && boundary === at) return true;
    boundary += w.text.length + (i && !w.join ? 1 : 0);
    return false;
  });
  if (!joined && at && at < p.text.length && !/\s/.test(p.text[at-1] + p.text[at])) {
    const next = p.text.slice(at).search(/\s/);
    const prev = p.text.slice(0,at).match(/\S+$/)?.[0].length ?? at;
    at = next >= 0 && (prev === at || next <= prev) ? at+next : at-prev;
  }
  const left = p.text.slice(0,at).trim(), right = p.text.slice(at).trim();
  if (!left || !right || p.end-p.start < .04) {
    ui["cue-message"].textContent = "Поставьте курсор между словами в реплике.";
    return;
  }
  let i = 0, length = 0;
  while (i < (p.words?.length || 0) && length < left.length) {
    const w = p.words[i++];
    length += w.text.length + (i > 1 && !w.join ? 1 : 0);
  }
  const whole = i > 0 && i < p.words.length && length === left.length && wordText(p.words) === p.text;
  const estimate = p.start + (p.end-p.start) * at / p.text.length;
  const midpoint = whole ? (p.words[i-1].end + p.words[i].start)/2 : estimate;
  const cut = Math.max(p.start+.01, Math.min(p.end-.01, midpoint));
  const next = {speaker:p.speaker,manualSpeaker:p.manualSpeaker,channel:p.channel,text:right,start:cut,end:p.end,
    words:whole ? p.words.slice(i) : []};
  p.text = left;
  p.end = cut;
  p.words = whole ? p.words.slice(0,i) : [];
  p.checked = false;
  clampWords(p);
  clampWords(next);
  cues().splice(cue+1,0,next);
  cue++;
  rebuild("Разделение реплики");
  focusCue(cue);
};

ui.merge.onclick = () => {
  const p = currentCue(), next = cues()[cue+1];
  if (!next) return;
  if (state.result.channel_mode && p.channel !== next.channel) {
    ui["cue-message"].textContent = "Для раздельных каналов объединяйте реплики одного канала.";
    return;
  }
  if (p.speaker !== next.speaker && !confirm("Оставить говорящего первой реплики?")) return;
  p.text = (p.text.trimEnd() + (next.words?.[0]?.join ? "" : " ") + next.text.trimStart()).trim();
  p.end = Math.max(p.end,next.end);
  p.start = Math.min(p.start,next.start);
  p.words = [...(p.words || []), ...(next.words || [])];
  if (wordText(p.words) !== p.text) p.words = [];
  p.comment = [p.comment,next.comment].filter(Boolean).join("\n");
  p.bookmark = !!(p.bookmark || next.bookmark);
  p.checked = false;
  cues().splice(cue+1,1);
  rebuild("Объединение реплик");
  focusCue(cue);
};

function clampWords(p) {
  const clamp = time => Math.min(p.end,Math.max(p.start,time));
  p.words = (p.words || []).map(w => ({...w,start:clamp(w.start),end:clamp(w.end)}));
}

function showTimes(p) {
  ui["cue-start"].value = p.start.toFixed(3);
  ui["cue-end"].value = p.end.toFixed(3);
  ui["wave-label"].textContent = "Реплика " + (cue+1) + " · " + p.start.toFixed(2) + " – "
    + p.end.toFixed(2) + " с · Перетащите границу";
}
function applyTimes(start,end) {
  const p = currentCue();
  const min = cues()[cue-1]?.start ?? 0;
  const max = cues()[cue+1]?.start ?? state.result.duration_s;
  if (!(start >= min && start <= max && end-start >= .01 && end <= state.result.duration_s + .001)) {
    showTimes(p);
    ui["cue-message"].textContent = "Проверьте длительность и порядок реплик.";
    draw();
    return;
  }
  p.start = start;
  p.end = end;
  clampWords(p);
  p.checked = false;
  rebuild("Границы реплики");
}
for (const id of ["cue-start","cue-end"]) {
  ui[id].onchange = () => applyTimes(ui["cue-start"].valueAsNumber,ui["cue-end"].valueAsNumber);
}
ui["wave-edit"].onclick = () => signal.scrollIntoView({block:"center"});
ui["return-cue"].onclick = () => focusCue(cue);

function drawHandles(ctx, scale, h, color) {
  if (!editing || !currentCue()) return;
  const {start,end} = moving || currentCue();
  ctx.fillStyle = color;
  const unit = devicePixelRatio;
  for (const [time, y] of [[start,0],[end,h-14*unit]]) {
    const x = time * scale;
    ctx.fillRect(x-unit,0,2*unit,h);
    ctx.fillRect(x-7*unit,y,14*unit,14*unit);
  }
}

function grabHandle(event) {
  if (!editing || !currentCue()) return false;
  const {start,end} = currentCue();
  const radius = 14 * state.result.duration_s / signal.clientWidth;
  const left = Math.abs(position(event)-start) < radius;
  const right = Math.abs(position(event)-end) < radius;
  if (!left && !right) return false;
  const first = left && (!right || event.offsetY < signal.clientHeight/2);
  moving = {first,start,end};
  return true;
}
function moveHandle(event) {
  const t = position(event);
  if (moving.first) moving.start = Math.max(cues()[cue-1]?.start ?? 0,
    Math.min(t,moving.end-.011,cues()[cue+1]?.start ?? Infinity));
  else moving.end = Math.min(state.result.duration_s,Math.max(t,moving.start+.011));
  showTimes(moving);
  draw();
}
function finishHandle(event) {
  moveHandle(event);
  const {start,end} = moving;
  moving = null;
  if (start !== currentCue().start || end !== currentCue().end) applyTimes(start,end);
}

function uncertainWord(word) {
  return Number.isFinite(word.confidence) && word.confidence < 0.55 && !word.estimated;
}

function warningFor(p) {
  if (alternatives.has(p)) return "Модели дали разные варианты";
  if (p.checked) return "";
  if (p.words?.some(uncertainWord)) return "Низкая оценка распознавания слова";
  const text = p.text.trim();
  if (!text || /\?{2,}|неразборчиво|не слышно|<unk>|\[шум\]|…/iu.test(text)) return "Возможен пропуск";
  if (/(?:^|[^\p{L}])([\p{L}]{2,})[ ,]+\1(?!\p{L})/iu.test(text)) return "Повтор слова";
  if (state.result.num_speakers > 1 && !p.speaker) return "Неизвестный говорящий";
  if (text.length > 10 && text.length > 24 * (p.end - p.start)) return "Непривычно быстрая речь";
  if (/\d{3}|(?:[а-яё][a-z]|[a-z][а-яё])/iu.test(text)) return "Проверьте число или написание";
  if (p.words?.some(w => w.end <= w.start)) return "Уточните время слова";
  return "";
}

function decorateCue(row, p) {
  const reason = warningFor(p);
  row.classList.toggle("uncertain",!!reason);
  row.title = reason;
  for (const word of row.querySelectorAll(".low-score")) {
    word.classList.toggle("reviewed", !!p.checked);
  }
  const body = row.lastElementChild;
  body.querySelector(".annotation")?.remove();
  if (p.bookmark || p.comment) {
    const note = document.createElement("small");
    note.className = "annotation";
    note.textContent = [p.bookmark ? "★ Закладка" : "",p.comment].filter(Boolean).join(" · ");
    body.append(note);
  }
}

function proofList() {
  const mode = ui["proof-mode"].value;
  return cues().flatMap((p,i) => {
    const match = mode === "all" || (mode === "bookmarks" ? p.bookmark || p.comment : warningFor(p));
    return match ? [i] : [];
  });
}

function updateProof() {
  const items = proofList();
  const issueCount = ui["proof-mode"].value === "issues" ? items.length : cues().filter(warningFor).length;
  ui.issues.textContent = issueCount ? " · " + issueCount : "";
  ui["next-cue"].disabled = ui["back-cue"].disabled = !items.length;
  const p = currentCue();
  ui["listen-cue"].disabled = !state.file || !p;
  ui.checked.disabled = !p || !items.includes(cue) || !!p.checked || alternatives.has(p);
  const position = items.indexOf(cue);
  ui["proof-note"].textContent = !items.length ? "Подходящих реплик нет." :
    (position >= 0 ? (position+1) + " из " + items.length + " · " + (warningFor(p) || p.comment || stamp(p.start)) :
    "Подходящих реплик — " + items.length + ". Нажмите «Далее».") +
    (state.file ? "" : " Подключите аудио для прослушивания.");
}
function listenCue() {
  const p = currentCue(), context = Number(ui["context-seconds"].value);
  if (p && state.file) playFrom(Math.max(0,p.start-context), Math.min(state.result.duration_s,p.end+context));
}
function moveProof(step) {
  const items = proofList();
  if (!items.length) return;
  const next = step > 0 ? items.find(i => i > proofCursor) ?? items[0] :
    items.filter(i => i < proofCursor).at(-1) ?? items.at(-1);
  proofCursor = next;
  selectCue(next);
  rowAt(next)?.classList.add("inspecting");
  rowAt(next).lastElementChild.append(ui["proof-nav"]);
  ui["proof-nav"].hidden = !ui.proof.open;
  ui.reason.textContent = warningFor(currentCue()) || stamp(currentCue().start);
  updateProof();
  listenCue();
  rowAt(next)?.scrollIntoView({block:"nearest"});
}
ui["proof-nav"].onclick = event => event.stopPropagation();
ui["prev-issue"].onclick = () => moveProof(-1);
ui["next-issue"].onclick = () => moveProof(1);
ui["correct-issue"].onclick = () => focusCue(cue,true);
ui.proof.ontoggle = () => {
  if (!ui.proof.open) {
    ui["proof-nav"].hidden = true;
    rowAt(cue)?.classList.remove("inspecting");
  }
};
document.addEventListener("keydown", event => {
  if (!ui.proof.open || ui.result.hidden || !ui.editor.hidden || !event.altKey || event.ctrlKey ||
      event.metaKey || document.querySelector("dialog[open]")) return;
  if (event.code === "ArrowDown" || event.code === "ArrowUp") {
    event.preventDefault();
    moveProof(event.code === "ArrowDown" ? 1 : -1);
  }
});
ui["proof-mode"].onchange = () => { proofCursor = -1; selectCue(cue); updateProof(); };
ui["next-cue"].onclick = () => moveProof(1);
ui["back-cue"].onclick = () => moveProof(-1);
ui["listen-cue"].onclick = listenCue;
ui.checked.onclick = () => {
  currentCue().checked = true;
  decorateCue(rowAt(cue),currentCue());
  documentChanged("Проверено");
  if (ui["proof-mode"].value === "issues") moveProof(1);
};
