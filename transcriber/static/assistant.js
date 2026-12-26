"use strict";

const aiStatus = ui["ai-status"];
let conversation = [];
let aiVersion = 0;
let aiConfigured = false;
let templates = new Map();
if (!confidential) try { templates = new Map(JSON.parse(localStorage.getItem("transcriber.templates") || "[]")); } catch {}

function resetAssistant() {
  clearResearch();
  aiVersion++;
  conversation = [];
  ui.dialogue.replaceChildren();
  ui.answer.hidden = true;
  ui["answer-text"].replaceChildren();
  ui["copy-answer"].onclick = ui["download-answer"].onclick = null;
  ui.prompt.value = "";
  aiStatus.textContent = "";
}

function connection() {
  return {provider:ui.provider.value, port:ui["ai-port"].valueAsNumber,
    context:ui.context.valueAsNumber, model:ui.llm.value.trim()};
}

ui.assistant.ontoggle = async () => {
  if (!ui.assistant.open || aiConfigured) return;
  aiConfigured = true;
  const snapshot = JSON.stringify(connection());
  try {
    const response = await fetch("/api/ai/settings");
    if (!response.ok) throw new Error();
    const settings = await response.json();
    if (JSON.stringify(connection()) !== snapshot) return;
    ui.provider.value = settings.provider;
    ui["ai-port"].value = settings.port;
    ui.context.value = settings.context;
    ui.llm.value = settings.model;
  } catch { aiStatus.textContent = "Не удалось восстановить выбор модели."; }
};
ui.provider.onchange = () => {
  ui["ai-port"].value = {ollama:11434,lmstudio:1234,openai:8080}[ui.provider.value];
  ui["ai-port"].onchange();
};
ui["ai-port"].onchange = () => {
  ui.llm.value = "";
  ui.llms.replaceChildren();
  aiStatus.textContent = "";
};
ui["list-llms"].onclick = async () => {
  const cfg = connection();
  ui["list-llms"].disabled = true;
  aiStatus.textContent = "Запрашиваем список…";
  try {
    const response = await postJSON("/api/ai/models",cfg);
    const names = await response.json();
    if (cfg.port !== connection().port || cfg.provider !== connection().provider) return;
    ui.llms.replaceChildren(...names.map(name => new Option(name,name)));
    if (!names.includes(ui.llm.value)) ui.llm.value = names[0] || "";
    aiStatus.textContent = names.length ? "Доступно моделей — " + names.length + ". Выберите имя из списка."
      : "Модели не найдены. Загрузите модель в локальном сервере.";
  } catch (error) { aiStatus.textContent = error.message; }
  finally { ui["list-llms"].disabled = false; }
};

function renderTemplates() {
  ui["saved-templates"].replaceChildren(new Option("Новый шаблон",""),
    ...[...templates.keys()].map(name => new Option(name,name)));
}
renderTemplates();
ui["saved-templates"].onchange = () => {
  const key = ui["saved-templates"].value;
  ui["template-name"].value = key;
  ui.prompt.value = templates.get(key) || "";
};
function storeTemplates() {
  try {
    localStorage.setItem("transcriber.templates", JSON.stringify([...templates]));
    aiStatus.textContent = "Шаблоны обновлены в этом браузере.";
  } catch { aiStatus.textContent = "Не удалось сохранить шаблоны."; }
  renderTemplates();
}
ui["save-template"].onclick = () => {
  const name = ui["template-name"].value.trim();
  if (!name || !ui.prompt.value.trim()) {
    aiStatus.textContent = "Введите название и текст шаблона.";
    return;
  }
  if (templates.has(name) && !confirm("Заменить шаблон с этим именем?")) return;
  templates.set(name,ui.prompt.value);
  storeTemplates();
  ui["saved-templates"].value = name;
};
ui["delete-template"].onclick = () => {
  const name = ui["saved-templates"].value;
  if (!name || !confirm("Удалить выбранный шаблон?")) return;
  templates.delete(name);
  storeTemplates();
  ui["saved-templates"].onchange();
};

ui.task.onchange = () => {
  const chat = ui.task.value === "chat";
  const custom = ui.task.value === "custom";
  ui.prompt.hidden = !chat && !custom;
  ui.prompt.placeholder = chat ? "Задайте вопрос о записи" : "Что сделать с текстом?";
  ui.templates.hidden = !custom;
  ui["clear-dialogue"].hidden = ui.dialogue.hidden = !chat;
  ui.generate.textContent = chat ? "Спросить" : "Выполнить";
  ui.prompt.value = custom ? templates.get(ui["saved-templates"].value) || "" : "";
  ui.answer.hidden = true;
  aiStatus.textContent = "";
};
ui["clear-dialogue"].onclick = resetAssistant;

function appendAnswer(container, text) {
  container.replaceChildren();
  const pattern = /\[?(\d{1,3}):([0-5]\d):([0-5]\d)\]?/g;
  let index = 0;
  for (const match of text.matchAll(pattern)) {
    const seconds = Number(match[1])*3600 + Number(match[2])*60 + Number(match[3]);
    if (!state.file || seconds > state.result.duration_s) continue;
    const seek = document.createElement("button");
    seek.className = "seek";
    seek.textContent = match[0];
    seek.onclick = () => playFrom(seconds);
    container.append(text.slice(index,match.index),seek);
    index = match.index + match[0].length;
  }
  container.append(text.slice(index));
}

ui.generate.onclick = async () => {
  const cfg = connection();
  const task = ui.task.value;
  const prompt = ui.prompt.hidden ? "" : ui.prompt.value.trim();
  const version = aiVersion;
  if (!cfg.model || (!ui.prompt.hidden && !prompt)) {
    aiStatus.textContent = !cfg.model ? "Укажите имя модели." : "Введите вопрос или инструкцию.";
    return;
  }
  const text = lines(false,true).join("\n");
  if (!text.trim()) { aiStatus.textContent = "В записи нет текста."; return; }
  ui.generate.disabled = ui.task.disabled = ui["list-llms"].disabled = true;
  ui.prompt.readOnly = true;
  ui.answer.hidden = true;
  aiStatus.textContent = "Модель обрабатывает текст…";
  try {
    const response = await postJSON("/api/ai/generate", {
      connection:cfg, task, prompt, text, history:task === "chat" ? conversation.slice(-12) : []
    });
    const data = await response.json();
    if (version !== aiVersion) return;
    if (task === "chat") {
      conversation.push([prompt,data.answer]);
      const question = document.createElement("strong");
      question.textContent = prompt;
      const reply = document.createElement("p");
      appendAnswer(reply,data.answer);
      ui.dialogue.append(question,reply);
      ui.dialogue.scrollTop = ui.dialogue.scrollHeight;
      ui.prompt.value = "";
    } else appendAnswer(ui["answer-text"],data.answer);
    ui["answer-text"].hidden = task === "chat";
    ui.answer.hidden = false;
    ui["copy-answer"].onclick = () => copyText(data.answer);
    ui["download-answer"].onclick = () => saveBlob(data.answer,state.result.title + "-" + task + ".md");
    aiStatus.textContent = cfg.model + " · Частей текста — " + data.parts
      + (data.saved ? "" : " · Настройки модели не удалось записать.");
  } catch (error) { if (version === aiVersion) aiStatus.textContent = error.message; }
  finally {
    ui.generate.disabled = ui.task.disabled = ui["list-llms"].disabled = false;
    ui.prompt.readOnly = false;
  }
};
