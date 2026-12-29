"use strict";

// Changing a selection is local. Only the two explicit installation actions can fetch weights.
let catalogueSequence = 0;
let requestingModel = false;
const installButton = elements["install-btn"];
const installSpeakers = elements["get-speakers"];
const secondDetector = elements["get-vad"];

async function refreshModels() {
  const request = ++catalogueSequence;
  try {
    const response = await fetch("/api/models");
    if (!response.ok) throw new Error();
    const catalogue = await response.json();
    if (request !== catalogueSequence) return;
    models = catalogue;
    renderModels();
  } catch {
    if (request === catalogueSequence) modelError("Не удалось открыть каталог. Повторите попытку.");
  }
}

function radioRow(group,value,checked,title,description,info) {
  const label = document.createElement("label");
  const input = document.createElement("input");
  input.type = "radio";
  input.name = group;
  input.value = value;
  input.checked = checked;
  input.disabled = requestingModel || health.busy;
  const copy = document.createElement("span");
  const name = document.createElement("strong");
  name.textContent = title;
  copy.append(name);
  if (description) {
    const detail = document.createElement("small");
    detail.textContent = description;
    copy.append(detail);
  }
  label.append(input,copy);
  if (info) {
    const note = document.createElement("span");
    note.className = "size";
    note.textContent = info;
    label.append(note);
  }
  return {label,input};
}

function renderModels() {
  if (!health || !models.length) return;
  const list = elements["model-list"];
  list.replaceChildren();
  document.querySelectorAll("[data-version]").forEach(button => {
    button.setAttribute("aria-pressed", String(version === button.dataset.version));
    button.disabled = requestingModel || health.busy;
  });
  const group = models.filter(item => item.version === version);
  const selected = group.find(item=>item.id===selectedModel)
    || group.find(item=>item.id===health.model.id && health.ready)
    || group.find(item=>item.variants.some(v=>v.installed)) || group[0];
  selectedModel = selected.id;
  const tiny = version === "tinyasr";
  elements["weights-link"].href = selected.source;
  elements["weights-link"].textContent = tiny ? "TelegramMessenger" : "istupakov";
  elements["tiny-runtime"].hidden = elements["tiny-picker"].hidden = !tiny;
  list.hidden = tiny;
  if (tiny) {
    const languages = elements["tiny-language"];
    languages.disabled = requestingModel || health.busy;
    languages.replaceChildren(...group.map(item => {
      const status = health.ready && health.model.id === item.id ? " · В работе"
        : item.variants[0].installed ? " · На диске" : "";
      return new Option(item.title.replace("TinyASR · ", "") + status, item.id);
    }));
    languages.value = selected.id;
    languages.onchange = () => {
      selectedModel = languages.value;
      renderWeights(group.find(item => item.id === selectedModel));
    };
  } else {
    for (const item of group) {
      const active = health.ready && health.model.id===item.id;
      const note = active ? "В работе" : item.variants.some(v=>v.installed) ? "На диске" : "";
      const {label,input} = radioRow("model",item.id,item===selected,
        item.title.replace(/^GigaAM v[34] /,""),item.description,note);
      label.className = "model-row";
      input.onchange = () => {
        selectedModel = item.id;
        renderWeights(item);
      };
      list.append(label);
    }
  }
  elements.install.hidden = false;
  renderWeights(selected);
}

function renderWeights(item) {
  const variants = elements["weight-options"];
  if (item.version === "tinyasr") elements["tiny-pack"].textContent = item.description;
  variants.replaceChildren();
  const current = health.ready && item.id===health.model.id;
  const precision = choices.get(item.id) || (current ? health.model.precision :
    item.variants.find(v=>v.installed)?.precision || item.variants.at(-1).precision);
  choices.set(item.id,precision);
  elements["choice-title"].textContent = item.title;
  for (const v of [...item.variants].reverse()) {
    const active = current && v.precision===health.model.precision;
    const {label,input} = radioRow("precision",v.precision,v.precision===precision,
      v.precision.toUpperCase(),active ? "В работе" : v.installed ? "На диске" : "",fileSize(v.bytes));
    input.onchange = () => {
      choices.set(item.id,v.precision);
      updateInstall();
    };
    variants.append(label);
  }
  updateInstall();
}

function updateInstall() {
  const item = models.find(m=>m.id===selectedModel);
  if (!item || !health) return;
  const variant = item.variants.find(v=>v.precision===choices.get(item.id));
  const active = health.ready && health.model.id===item.id && health.model.precision===variant.precision;
  const tiny = item.version === "tinyasr";
  const main = health.vad.options.find(v=>v.id===(tiny ? "silero-vad" : health.vad.default));
  const extra = health.vad.options.find(v=>v.id!==main.id);
  const offline = health.offline || confidential;
  const busy = requestingModel || health.busy;
  const addSpeakers = !health.speakers.installed && !offline;
  const addDetector = !tiny && extra && !extra.installed && !offline;
  const damaged = health.speakers.damaged || [];
  const missing = health.speakers.missing || [];
  const speakerInfo = [
    damaged.length ? "Повреждены: "+damaged.join(", ") : "",
    offline && missing.length ? "Отсутствуют: "+missing.join(", ") : ""
  ].filter(Boolean).join(". ");
  elements["speaker-option"].hidden = !addSpeakers;
  elements["speaker-action"].textContent = damaged.length ? "Восстановить разделение голосов" : "Разделение голосов";
  elements["speaker-files"].textContent = speakerInfo ? "Разделение голосов. "+speakerInfo+"." : "";
  elements["vad-option"].hidden = !addDetector;
  if (addDetector) {
    elements["extra-name"].textContent = extra.label;
    elements["extra-size"].textContent = fileSize(extra.bytes);
  }
  installSpeakers.disabled = secondDetector.disabled = busy;
  const speakers = addSpeakers && installSpeakers.checked;
  const detector = addDetector && secondDetector.checked;
  elements["required-vad"].textContent = main.installed ? "" : offline ?
    "Для работы нужен "+main.label+". Проверьте в папке models: "+(main.files || []).join(", ")+".":
    "В загрузку входит "+main.label+" ("+fileSize(main.bytes)+").";
  elements.dependencies.hidden = !addSpeakers && !addDetector && !speakerInfo && main.installed;
  const download = !variant.installed || !main.installed || speakers || detector;
  const back = active && !download;
  const bytes = (variant.installed?0:variant.bytes)+(main.installed?0:main.bytes)
    +(speakers?34274052:0)+(detector?extra.bytes:0);
  const unavailable = offline && download;
  elements["choice-state"].textContent = unavailable ? (variant.installed ? "Нет обязательного детектора речи." :
    "В офлайн-режиме выберите модель с диска.") :
    !download ? "" : "К загрузке около "+fileSize(bytes);
  installButton.textContent = busy ? "Подготовка…" : download ? "Скачать" : back ? "К расшифровке" : "Использовать";
  installButton.disabled = busy || unavailable;
  installButton.onclick = () => {
    if (back) showView(state.result ? "result" : "studio");
    else prepareModel(item.id,variant.precision,download,speakers,detector);
  };
  elements.repair.hidden = offline || busy || !health.model_error || download;
  elements.repair.onclick = () => prepareModel(item.id,variant.precision,true,false,false);
}

async function prepareModel(id,precision,download,speakers,extra) {
  if (requestingModel || health.busy) return;
  requestingModel = true;
  renderModels();
  const params = new URLSearchParams({download:String(download),speakers:String(!!speakers),extra_vad:String(!!extra)});
  try {
    const response = await fetch("/api/models/"+id+"/"+precision+"?"+params,{method:"POST"});
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    await pollHealth();
    await refreshModels();
  } catch(error) {
    modelError(error.message || "Не удалось подготовить модель.");
  } finally {
    requestingModel = false;
    renderModels();
  }
}

document.querySelectorAll("[data-version]").forEach(button=>{
  button.onclick = () => { version = button.dataset.version; renderModels(); };
});
installSpeakers.onchange = secondDetector.onchange = updateInstall;
