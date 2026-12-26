"use strict";

// Only opted-in transcripts are persisted. Audio never enters IndexedDB.
let storage;
let revision = 0;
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
  const token = ++revision;
  doc.stored = true;
  try {
    await library("put", {id, date: Date.now(), doc});
    if (doc !== state.result || token !== revision) return;
    if (doc.masked) rememberActive(id);
    doc.rawDirty = doc.unsaved = state.dirty = false;
    ui["edit-state"].textContent = "Сохранено в этом браузере";
    updateLibraryButton();
  } catch {
    doc.stored = false;
    if (doc === state.result) {
      state.dirty = true;
      updateLibraryButton();
    }
    setStatus("Не удалось сохранить в браузере. Скачайте документ.");
  }
}

function autoSave() {
  const doc = state.result;
  if (doc?.stored) persist(doc, state.jobId);
}
ui.keep.onclick = () => persist(state.result, state.jobId);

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
      open.onclick = () => openSaved(id, doc);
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
        if (state.jobId === id && state.result) state.result.favorite = !doc.favorite;
        doc.favorite = !doc.favorite;
        await persist(doc,id);
        showLibrary();
      };
      remove.onclick = async () => {
        if (!confirm("Удалить из библиотеки браузера? Файл на сервере останется.")) return;
        try {
          await library("delete", id);
          if (state.jobId === id && state.result) {
            state.result.stored = false;
            updateLibraryButton();
          }
          showLibrary();
        } catch { setStatus("Удалить не удалось."); }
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
