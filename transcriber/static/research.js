"use strict";

const researchStatus = ui["research-status"];
let researchRun = 0;
function clearResearch() {
  researchRun++;
  ui["source-list"].replaceChildren();
  ui.citations.replaceChildren();
  ui.question.value = researchStatus.textContent = "";
  ui.research.open = false;
}

for (const op of ["load","unload","memory"]) ui["llm-"+op].onclick = async () => {
  const panel = ui["llm-info"];
  panel.textContent = "Проверяем Ollama…";
  try {
    const data = await (await postJSON("/api/ai/"+op,connection())).json();
    panel.textContent = "Веса ≈ "+data.size+" МиБ · В памяти ≈ "+data.loaded+
      " МиБ, из них VRAM ≈ "+data.vram+" МиБ. Контекст требует дополнительной памяти.";
  } catch(error) { panel.textContent = error.message; }
};

ui["select-sources"].onclick = async () => {
  const run = ++researchRun;
  ui.citations.replaceChildren();
  ui["source-list"].replaceChildren();
  try {
    const docs = await library("getAll");
    if (run!==researchRun || vaultLocked()) return;
    if (!docs.some(d=>d.id===state.jobId)) docs.unshift({id:state.jobId,doc:state.result});
    for (const {id,doc} of docs) {
      const row = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.value = id;
      check.checked = id===state.jobId;
      row.append(check,doc.title);
      ui["source-list"].append(row);
    }
    researchStatus.textContent = "";
  } catch { researchStatus.textContent = "Откройте библиотеку и повторите выбор."; }
};
ui["every-source"].onclick = async () => {
  if (!ui["source-list"].childElementCount) await ui["select-sources"].onclick();
  ui["source-list"].querySelectorAll("input").forEach(el=>{el.checked=true;});
};

for (const mode of ["rank","exact","ask-sources","compare-sources"]) ui[mode].onclick = async () => {
  const run = ++researchRun;
  const question = ui.question.value.trim();
  const model = ui.embedder.value.trim();
  const compare = mode==="compare-sources";
  const selected = [...ui["source-list"].querySelectorAll(":checked")];
  const cfg = connection();
  ui.citations.replaceChildren();
  researchStatus.textContent = "Ищем…";
  try {
    if (selected.length<(compare?2:1)) throw Error("Выберите записи для этой операции.");
    if (!question && !compare) throw Error("Введите вопрос или фразу.");
    if (mode==="rank" && !model) throw Error("Укажите модель векторизации.");
    const entries = [];
    for (const {value:id} of selected) {
      const doc = id===String(state.jobId)?state.result:(await library("get",id))?.doc;
      if (!doc || vaultLocked() || run!==researchRun) throw Error("Обновите список записей.");
      doc.paragraphs.forEach((p,i)=>{
        for (let n=0;n<p.text.length;n+=1600)
          entries.push({id,i,title:doc.title,time:formatSeconds(p.start),text:p.text.slice(n,n+1600)});
      });
    }
    let found = entries;
    if (mode==="exact") {
      found = entries.filter(p=>p.text.toLocaleLowerCase().includes(question.toLocaleLowerCase()));
    } else if (model && !compare) {
      const indices = await (await postJSON("/api/ai/rank",{
        connection:{...cfg,model}, question, passages:entries.map(e=>e.text)
      })).json();
      found = indices.map(i=>entries[i]);
    }
    if (run!==researchRun || vaultLocked()) return;
    const label = (p,i)=>"[S"+(i+1)+"] "+p.title+" · "+p.time;
    const pane = ui.citations;
    const buttons = new Map();
    const jump = (p,i)=>{
      const button = document.createElement("button");
      button.textContent = label(p,i);
      button.onclick = async () => {
        if (p.id!==String(state.jobId)) {
          try {
            const item = await library("get",p.id);
            if (!item || vaultLocked() || run!==researchRun) throw Error();
            openSaved(p.id,item.doc);
          } catch { researchStatus.textContent = "Обновите список записей."; return; }
        }
        if (String(state.jobId)===p.id) focusCue(p.i);
      };
      return button;
    };
    if ((compare || mode==="ask-sources") && found.length) {
      researchStatus.textContent = "Готовим ответ…";
      const text = found.map((p,i)=>label(p,i)+" "+p.text).join("\n");
      const result = await (await postJSON("/api/ai/generate",{
        connection:cfg, text, task:compare?"compare":"sources",prompt:question
      })).json();
      if (run!==researchRun || vaultLocked()) return;
      const answer = document.createElement("p");
      for (const part of result.answer.split(/(\[S\d+\])/g)) {
        const index = Number(part.slice(2,-1))-1;
        if (/^\[S\d+\]$/.test(part) && found[index]) {
          buttons.set(index,true);
          answer.append(jump(found[index],index));
        } else answer.append(part);
      }
      pane.append(answer);
    }
    researchStatus.textContent = "Фрагментов — "+found.length+(found.length>100?" · Показаны первые 100 и цитаты":"");
    found.forEach((p,i)=>{
      if (i>=100 && !buttons.has(i)) return;
      const line = document.createElement("p");
      line.append(jump(p,i)," "+p.text);
      pane.append(line);
    });
  } catch(error) { if (run===researchRun) researchStatus.textContent = error.message; }
};
