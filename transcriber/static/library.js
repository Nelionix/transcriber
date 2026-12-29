"use strict";

// Only opted-in transcripts are persisted. Audio never enters IndexedDB.
let storage;
const updates = !confidential && typeof BroadcastChannel !== "undefined"
  ? new BroadcastChannel("transcriber.library.updates") : null;
if (updates) updates.onmessage = ({data}) => {
  if (data.voices) clearProfiles();
  if (data.removed && state.result?.stored && state.jobId === data.id) {
    state.result.stored = false;
    state.dirty = true;
    ui["edit-state"].textContent = "Документ удалён в другой вкладке. Автосохранение остановлено.";
    updateLibraryButton();
  }
  if (!ui.recent.hidden && !vaultLocked()) showLibrary();
};
function database() {
  if (!storage) storage = new Promise((resolve, reject) => {
    const open = indexedDB.open("transcriber.library", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("docs", {keyPath: "id"});
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
  return storage;
}
async function rawStore(method, ...values) {
  if (confidential) throw new Error("Приватный сеанс");
  const db = await database();
  return new Promise((resolve, reject) => {
    const tx = db.transaction("docs", method.startsWith("get") ? "readonly" : "readwrite");
    const request = tx.objectStore("docs")[method](...values);
    tx.oncomplete = () => resolve(request.result);
    tx.onabort = () => reject(tx.error);
  });
}

function updateLibraryButton() {
  ui.keep.textContent = state.result?.stored ? "Автосохранение включено" : "В библиотеку";
  ui.keep.disabled = !!state.result?.stored;
}

async function persist(doc, id) {
  const expected = doc.revision;
  const create = !doc.stored;
  const revision = crypto.getRandomValues(new Uint32Array(4)).join("-");
  // Reserve the next revision synchronously so rapid edits form a chain.
  doc.revision = revision;
  doc.stored = true;
  try {
    const snapshot = structuredClone(doc);
    snapshot.rawDirty = snapshot.unsaved = false;
    const saved = await changeDocument(id, current => {
      if (create ? !!current : !current || current.doc.revision !== expected) {
        throw new DocumentConflict();
      }
      if (current) snapshot.favorite = current.doc.favorite;
      return {id, date: Date.now(), doc: snapshot};
    });
    updates?.postMessage({id});
    if (doc !== state.result || revision !== doc.revision || !doc.stored) return;
    doc.favorite = saved.doc.favorite;
    if (doc.masked || id.startsWith("copy-")) rememberActive(id);
    doc.rawDirty = doc.unsaved = state.dirty = false;
    ui["edit-state"].textContent = "Сохранено в этом браузере";
    updateLibraryButton();
  } catch (error) {
    if (revision !== doc.revision) return;
    doc.stored = false;
    if (doc !== state.result) return;
    state.dirty = true;
    updateLibraryButton();
    const conflict = error instanceof DocumentConflict;
    ui["edit-state"].textContent = conflict
      ? "Документ изменён или удалён в другой вкладке. Скачайте свои правки или сохраните копию."
      : "Не удалось сохранить в браузере. Скачайте документ.";
    if (conflict) {
      doc.saveAsCopy = true;
      ui.keep.textContent = "Сохранить копию";
    }
  }
}

function autoSave() {
  const doc = state.result;
  if (doc?.stored) persist(doc, state.jobId);
}
ui.keep.onclick = () => {
  const doc = state.result;
  if (!doc || doc.stored) return;
  if (doc.saveAsCopy) {
    delete doc.saveAsCopy;
    state.jobId = "copy-" + crypto.getRandomValues(new Uint32Array(4)).join("-");
    doc.title += " (копия)";
    ui["result-title"].textContent = doc.title;
    documentChanged("Создание копии");
  }
  persist(doc, state.jobId);
};

async function showLibrary() {
  const search = ui.search.value.trim().toLocaleLowerCase();
  const favorites = ui.favorites.checked;
  try {
    const items = await library("getAll");
    if(vaultLocked()) return;
    if (search !== ui.search.value.trim().toLocaleLowerCase() || favorites !== ui.favorites.checked) return;
    ui.library.replaceChildren();
    for (const {id, date, doc} of items.sort((a,b) => b.date - a.date)) {
      if (favorites && !doc.favorite) continue;
      if (search && ![doc.title, doc.text, doc.rawDraft].some(x => x?.toLocaleLowerCase().includes(search))) continue;
      const row = document.createElement("div");
      row.className = "library-row";
      const open = document.createElement("button");
      open.textContent = doc.title;
      open.onclick = async () => {
        try {
          const latest = await library("get", id);
          if (latest && !vaultLocked()) openSaved(id, latest.doc);
          else showLibrary();
        } catch { setStatus("Не удалось открыть документ."); }
      };
      const time = document.createElement("time");
      time.className = "hint";
      time.textContent = new Date(date).toLocaleDateString("ru-RU") + " · " + formatSeconds(doc.duration_s);
      const star = document.createElement("button");
      star.setAttribute("aria-label", "В избранное · " + doc.title);
      star.setAttribute("aria-pressed", String(!!doc.favorite));
      star.textContent = doc.favorite ? "★" : "☆";
      const remove = document.createElement("button");
      remove.textContent = "Удалить";
      star.onclick = async () => {
        try {
          const saved = await changeDocument(id, item => {
            if (!item) throw new DocumentConflict();
            item.doc.favorite = !item.doc.favorite;
            return item;
          });
          if (state.jobId === id && state.result) state.result.favorite = saved.doc.favorite;
          updates?.postMessage({id});
        } catch { setStatus("Не удалось изменить избранное. Проверьте библиотеку."); }
        showLibrary();
      };
      remove.onclick = async () => {
        if (!confirm("Удалить из библиотеки браузера? Файл на сервере останется.")) return;
        try {
          await changeDocument(id, current => {
            if (current && current.doc.revision !== doc.revision) throw new DocumentConflict();
            return null;
          });
          updates?.postMessage({id, removed: true});
          if (state.jobId === id && state.result) {
            state.result.stored = false;
            updateLibraryButton();
          }
          showLibrary();
        } catch { setStatus("Документ изменился. Проверьте библиотеку."); showLibrary(); }
      };
      row.append(star, open, time, remove);
      ui.library.append(row);
    }
    if (!ui.library.childElementCount) ui.library.textContent = search || favorites
      ? "Совпадений нет." : "Нажмите «В библиотеку» у готовой расшифровки для автосохранения правок.";
  } catch { ui.library.textContent = vaultLocked() ? "Библиотека заблокирована." : "Локальное хранилище недоступно."; }
}

function openSaved(id, doc) {
  if (isBusy(state.status) || !canLeave()) return;
  releaseFile();
  const entry = batch.find(item => item.id === id);
  if (entry) {
    setFile(entry.file);
    entry.result = doc;
  }
  state.jobId = id;
  rememberActive(id);
  hideError();
  showResult(doc);
}

ui.search.oninput = showLibrary;
ui.favorites.onchange = showLibrary;
if (!confidential) try { ui.dictionary.value = localStorage.getItem("transcriber.dictionary") || ""; } catch {}
ui["save-dictionary"].onclick = () => {
  try {
    localStorage.setItem("transcriber.dictionary", ui.dictionary.value);
    ui["dictionary-status"].textContent = "Словарь сохранён в этом браузере.";
  } catch { ui["dictionary-status"].textContent = "Хранилище недоступно."; }
};
ui["apply-dictionary"].onclick = async () => {
  const doc = state.result;
  const snapshot = doc.markdown;
  const status = ui["dictionary-status"];
  try {
    const response = await postJSON("/api/replace", {
      document: exportDocument(), rules: ui.dictionary.value
    });
    const data = await response.json();
    if (doc !== state.result || snapshot !== doc.markdown) return;
    let count = 0;
    doc.paragraphs.forEach((p,i) => {
      if (p.text !== data.paragraphs[i].text) {
        setCueText(p, data.paragraphs[i].text);
        count++;
      }
    });
    if (count) { documentChanged(); renderLines(); }
    status.textContent = "Изменено реплик — " + count;
  } catch (error) { status.textContent = error.message; }
};

// Let the author choose replacements. Never persist correction candidates automatically.
ui["learn-rules"].onclick = () => {
  const panel = ui["learned-rules"], status = ui["dictionary-status"];
  panel.replaceChildren();
  const key = p => [p.start,p.end,p.speaker].join("/");
  const original = new Map(state.result.versions[0].paragraphs.map(p=>[key(p),p.text]));
  const offered = new Set();
  for (const p of state.result.paragraphs) {
    const source = original.get(key(p));
    if (!source || source === p.text) continue;
    const before = source.trim().split(/\s+/), after = p.text.trim().split(/\s+/);
    let first = 0;
    while (first < before.length && before[first] === after[first]) first++;
    while (before.length > first && after.length > first && before.at(-1) === after.at(-1)) {
      before.pop(); after.pop();
    }
    const terms = [before,after].map(words => words.slice(first).join(" ").replace(/^[«„"“]+|[.,!?:;»"”]+$/gu,""));
    if (terms.some(t=>!t || t.includes("=>") || t.length>100 || t.split(" ").length>5)) continue;
    const rule = terms.join(" => ");
    if (terms[0] === terms[1] || offered.has(rule)) continue;
    offered.add(rule);
    const add = document.createElement("button");
    add.className = "text-action";
    add.textContent = "+ "+rule;
    add.onclick = () => {
      const current = ui.dictionary.value.trim();
      const lines = current ? current.split(/\r?\n/) : [];
      if (lines.some(line=>line.split("=>")[0].trim().toLowerCase()===terms[0].toLowerCase())) {
        status.textContent = "Для этого слова уже есть правило. Проверьте словарь.";
        return;
      }
      const updated = [...lines, rule].join("\n");
      if (updated.length > ui.dictionary.maxLength || lines.length >= 500) {
        status.textContent = "В словаре нет места для нового правила.";
        return;
      }
      ui.dictionary.value = updated;
      add.remove();
      status.textContent = "Добавлено в поле словаря. Правило ещё не сохранено.";
    };
    panel.append(add);
    if (offered.size >= 100) break;
  }
  status.textContent = offered.size ? "Выберите замены для словаря." : "Нет коротких замен для добавления.";
};
