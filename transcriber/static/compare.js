"use strict";

const alternatives = new Map();

async function loadVariants() {
  const panel = ui.compare.open && !ui.result.hidden;
  const message = panel ? ui.comparison : ui.metrics;
  try {
    const response = await fetch("/api/models");
    if (!response.ok) throw new Error();
    const available = (await response.json()).flatMap(m => m.variants.filter(v => v.installed)
      .map(v => [m.id + ":" + v.precision, m.title + " · " + v.precision.toUpperCase()]));
    ui.second.replaceChildren();
    ui.candidates.replaceChildren();
    let checked = 0;
    for (const [id,label] of available) {
      const row = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.value = id;
      const active = id === health?.model.id + ":" + health?.model.precision;
      check.checked = active || (!checked && !active);
      if (check.checked && !active) checked++;
      row.append(check,label);
      ui.candidates.append(row);
      ui.second.add(new Option(label,id));
    }
    const other = available.find(([id]) => id !== state.result?.variant);
    if (other) ui.second.value = other[0];
    if (available.length < 2) message.textContent = "Для сравнения установите ещё одну модель в каталоге.";
  } catch { message.textContent = "Не удалось получить список установленных моделей."; }
}
ui.benchmark.ontoggle = () => { if (ui.benchmark.open) loadVariants(); };
ui.compare.ontoggle = () => { if (ui.compare.open) loadVariants(); };

async function measure(trial) {
  const body = new FormData();
  body.append("file",state.file);
  body.append("trial",JSON.stringify(trial));
  const response = await fetch("/api/benchmark", {method:"POST",body});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

ui["test-models"].onclick = async () => {
  const variants = [...ui.candidates.querySelectorAll("input:checked")].map(el => el.value);
  const reference = ui.reference.value.trim();
  const priority = ui.priority.value;
  const file = state.file;
  const priorityName = ui.priority.selectedOptions[0].text;
  if (variants.length < 2 || variants.length > 8) {
    ui.metrics.textContent = "Выберите от двух до восьми установленных моделей.";
    return;
  }
  if (!reference && priority === "accuracy") {
    ui.metrics.textContent = "Для оценки точности добавьте эталонный текст.";
    return;
  }
  ui["test-models"].disabled = true;
  ui.metrics.textContent = "Тестируем модели по очереди…";
  try {
    const {rows, recommended} = await measure({variants, reference, priority});
    if (file !== state.file) return;
    const table = document.createElement("table");
    const header = table.createTHead().insertRow();
    const labels = ["Модель", "Скорость", "Пик RAM"];
    if (reference) labels.push("WER");
    for (const title of labels) {
      const th = document.createElement("th");
      th.textContent = title;
      header.append(th);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      const values = [row.variant+" · "+row.device.toUpperCase(),row.speed.toFixed(2) + "×", Math.ceil(row.memory) + " МиБ"];
      if (reference) values.push(row.wer == null ? "—" : (100 * row.wer).toFixed(1) + "%");
      for (const value of values) tr.insertCell().textContent = value;
    }
    ui.metrics.replaceChildren(table, "Рекомендуем " + recommended + " · " + priorityName);
  } catch (error) {
    if (file === state.file) ui.metrics.textContent = error.message;
  } finally { ui["test-models"].disabled = false; pollHealth(); }
};

function initComparison(doc) {
  alternatives.clear();
  ui.compare.hidden = !state.file || !doc.paragraphs.length;
  ui.compare.open = false;
  ui.comparison.textContent = "Выделение на волне расширяется до границ реплик.";
  ui.scope.replaceChildren(new Option("Вся запись","all"), new Option("Сомнительные места","issues"), new Option("По выделению","selection"));
  doc.paragraphs.forEach((p,i) => ui.scope.add(new Option("Реплика " + (i+1) + " · " + stamp(p.start),String(i))));
}

function addAlternative(p, body) {
  const alt = alternatives.get(p);
  if (!alt) return;
  const box = document.createElement("span");
  box.className = "alternative";
  const label = document.createElement("strong");
  label.textContent = alt.model;
  box.append(label, alt.text || "В этом интервале речь не обнаружена.");
  const actions = document.createElement("span");
  actions.className = "tools";
  function button(title, action) {
    const btn = document.createElement("button");
    btn.textContent = title;
    btn.onclick = action;
    actions.append(btn);
  }
  button("Слушать", () => playFrom(p.start,p.end));
  if (alt.text) button("Принять вариант", () => {
    setCueText(p, alt.text);
    alternatives.delete(p);
    documentChanged();
    renderLines();
  });
  button("Оставить исходный", () => { alternatives.delete(p); renderLines(); });
  box.append(actions);
  body.append(box);
}

ui["retry-asr"].onclick = async () => {
  const doc = state.result;
  const model = ui.second.value;
  const scope = ui.scope.value;
  const issues = scope === "issues";
  const parts = doc.paragraphs.filter((p,i) => scope === "all" || scope === String(i)
    || (issues && warningFor(p) && p.end > p.start)
    || (scope === "selection" && selection && p.start < selection[1] && p.end > selection[0]));
  if (issues && (!model || model === doc.variant)) {
    ui.comparison.textContent = "Для перепроверки выберите другую установленную модель.";
    return;
  }
  if (issues && !parts.length) {
    ui.comparison.textContent = "Нет сомнительных мест для проверки.";
    return;
  }
  if (issues && (parts.length > 256 || parts.reduce((s,p)=>s+p.end-p.start,0) > 7200)) {
    ui.comparison.textContent = "Более 256 реплик или двух часов. Проверьте запись по выделению.";
    return;
  }
  if (!parts.length || !model) {
    ui.comparison.textContent = "Выберите модель и фрагмент с речью.";
    return;
  }
  if (!issues && doc.channel_mode && !parts.every(p => p.channel === parts[0].channel)) {
    ui.comparison.textContent = "Для раздельных каналов выберите реплики одного говорящего.";
    return;
  }
  const trial = {variants: [model], sound: doc.sound || {}, vad: doc.vad_id};
  if (issues) {
    trial.passages = parts.map(p=>({start:p.start, end:p.end,
      channel:doc.channel_mode ? p.channel : null}));
  } else if (scope !== "all") {
    trial.start = parts[0].start;
    trial.end = Math.max(...parts.map(p => p.end));
  }
  if (!issues && doc.channel_mode && parts.every(p => p.channel === parts[0].channel)) trial.channel = parts[0].channel;
  ui["retry-asr"].disabled = true;
  ui.comparison.textContent = "Распознаём выбранный отрезок…";
  try {
    const snapshot = doc.versions[doc.versionIndex], file = state.file;
    const {rows} = await measure(trial);
    if (state.result !== doc || state.file !== file || snapshot !== doc.versions[doc.versionIndex]) {
      if (doc === state.result) ui.comparison.textContent = "Текст изменился. Повторите сравнение.";
      return;
    }
    alternatives.clear();
    const groups = parts.map(() => []);
    let i = 0;
    for (const word of rows[0].units) {
      if (issues) {
        groups[word.passage]?.push(word);
        continue;
      }
      while (i+1 < parts.length && word.start+word.end >= parts[i].end+parts[i+1].start) i++;
      groups[i].push(word);
    }
    parts.forEach((p,index) => {
      const text = wordText(groups[index]).trim();
      if (text !== p.text.trim()) alternatives.set(p,{model,text});
    });
    ui.comparison.textContent = alternatives.size ? "Различающихся реплик — " + alternatives.size
      + ". Выберите вариант под каждой репликой." : "Реплики совпали.";
    editing = false;
    renderLines();
  } catch (error) { if (doc === state.result) ui.comparison.textContent = error.message; }
  finally { ui["retry-asr"].disabled = false; pollHealth(); }
};
