"use strict";

const profilesEnabled = !confidential && !document.documentElement.dataset.remote;
const consent = ui["voice-consent"], voiceStatus = ui["profile-status"];
const participant = ui["profile-speaker"], clipMenu = ui["profile-clip"];
const voiceName = ui["profile-name"], applyVoice = ui["apply-voice"];
ui["voice-management"].hidden = !profilesEnabled;
let voiceRevision = 0;

function profileControls() {
  const available = !!state.file && clipMenu.selectedIndex>=0;
  ui["hear-profile"].disabled = !available;
  consent.disabled = !available;
  ui["save-voice"].disabled = !available || !consent.checked || !voiceName.value.trim();
  ui["match-voice"].disabled = !available || !consent.checked;
}

function resetVoice() {
  voiceRevision++;
  consent.checked = false;
  voiceStatus.textContent = "";
  applyVoice.hidden = true;
  applyVoice.onclick = null;
  profileControls();
}

function clearProfiles() {
  voiceName.value = "";
  ui["saved-voices"].replaceChildren();
  resetVoice();
}

consent.onchange = voiceName.oninput = profileControls;

function profileStore(key, action, write = false) {
  return serialized(async()=>{
    await syncSeal();
    if (!profilesEnabled || !key || key!==masterKey) throw Error();
    const row = await rawStore("get",voiceId);
    const profiles = row ? (await decryptItem(key,row)).profiles : [];
    const result = action(profiles);
    if (write) {
      if (profiles.length) await rawStore("put",await encryptItem(key,{id:voiceId,profiles}));
      else await rawStore("delete",voiceId);
      ui["saved-voices"].replaceChildren();
      updates?.postMessage({voices:true});
    }
    return result;
  });
}

async function listProfiles() {
  const holder = ui["saved-voices"];
  holder.replaceChildren();
  try {
    const key = masterKey;
    const names = await profileStore(key, rows => rows.map(p=>p.name));
    if (key!==masterKey) return;
    if (!names.length) holder.textContent = "Нет сохранённых профилей.";
    for (const name of names) {
      const button = document.createElement("button");
      button.textContent = "Удалить · "+name;
      button.onclick = async () => {
        if (!confirm("Удалить голосовой профиль «"+name+"»? Вписанные в тексты имена останутся.")) return;
        try {
          await profileStore(key, rows => {
            const i = rows.findIndex(p=>p.name===name);
            if (i>=0) rows.splice(i,1);
          },true);
          clearProfiles();
          await listProfiles();
        } catch { reportVault("Не удалось удалить профиль. Проверьте доступ к библиотеке."); }
      };
      holder.append(button);
    }
  } catch { reportVault("Сначала защитите или откройте библиотеку."); }
}
ui["list-voices"].onclick = listProfiles;

// Exclude known overlaps on mixed tracks. A separate channel keeps its original
// number even when the editor merges or renumbers the participants.
function voiceClips(doc, turns, id) {
  const clips = [];
  const blocked = doc.channel_mode ? [] : [...(doc.overlaps || []),
    ...turns.filter(p=>p.speaker!==id).map(p=>[p.start,p.end])].sort((a,b)=>a[0]-b[0]);
  let cursor = 0;
  for (const p of turns) {
    if (p.speaker!==id || (doc.channel_mode && !p.channel)) continue;
    const channel = doc.channel_mode ? p.channel : null;
    let start = p.start;
    const add = end => {
      if (end-start>=2) clips.push({start,end:Math.min(start+10,end),channel});
    };
    while (cursor<blocked.length && blocked[cursor][1]<=start) cursor++;
    for (let j=cursor; j<blocked.length && blocked[j][0]<p.end; j++) {
      add(blocked[j][0]);
      start = Math.max(start,blocked[j][1]);
    }
    add(p.end);
  }
  return clips.sort((a,b)=>(b.end-b.start)-(a.end-a.start));
}

function suggestVoice(profiles, vector) {
  const scores = profiles.filter(p=>p.vector.length===vector.length).map(p=>({
    name:p.name, score:p.vector.reduce((sum,n,i)=>sum+n*vector[i],0)
  })).sort((a,b)=>b.score-a.score);
  if (!scores.length || scores[0].score<0.6 || (scores[1] && scores[0].score-scores[1].score<0.08)) return null;
  return scores[0].name;
}

function nameSpeaker(doc, id, name) {
  doc.names[id] = name;
  for (const p of doc.paragraphs) {
    if (p.speaker===id || (!p.speaker && doc.num_speakers===1)) {
      p.speaker = id;
      p.manualSpeaker = true;
    }
  }
  setupNames(doc);
  documentChanged("Имя из голосового профиля");
  renderLines();
}

async function processVoice(save, clip) {
  if (!clip || !consent.checked || !profilesEnabled || state.result?.masked) return;
  const name = voiceName.value.trim(), id = Number(participant.value);
  const doc = state.result, file = state.file, key = masterKey;
  resetVoice();
  const revision = voiceRevision;
  const current = () => revision===voiceRevision && state.result===doc && state.file===file && key===masterKey;
  if (!key) {
    voiceStatus.textContent = "Сначала задайте пароль или откройте хранилище в разделе «Библиотека».";
    return;
  }
  if (!file || !doc || (save && !name)) return;
  voiceStatus.textContent = "Обрабатываем фрагмент…";
  try {
    const body = new FormData();
    body.append("file",file,"audio");
    body.append("sample",JSON.stringify({...clip,sound:doc.sound || {},consent:true}));
    const response = await fetch("/api/voice-sample",{method:"POST",body,cache:"no-store"});
    const {vector,error} = await response.json();
    if (!current()) return;
    if (!response.ok) { voiceStatus.textContent = error; return; }
    if (!Array.isArray(vector) || vector.length!==192 || !vector.every(Number.isFinite)) throw Error();
    const result = await profileStore(key,rows=>{
      if (!current()) throw Error();
      if (!save) return rows.length ? suggestVoice(rows,vector) : "";
      if (rows.some(p=>p.name===name)) throw new RangeError("Такое имя уже есть. Укажите другое имя.");
      if (rows.length>=50) throw new RangeError("Сохранено 50 профилей. Удалите ненужные в библиотеке.");
      rows.push({name,vector});
      return name;
    },save);
    if (!current()) return;
    if (save) {
      voiceStatus.textContent = "Профиль сохранён в этом браузере.";
      voiceName.value = "";
    } else if (result) {
      voiceStatus.textContent = "Возможное совпадение — "+result+". Проверьте голос на слух.";
      applyVoice.hidden = false;
      applyVoice.onclick = () => { if (current()) nameSpeaker(doc,id,result); };
    } else {
      voiceStatus.textContent = result==="" ? "Сначала сохраните профиль." : "Нет однозначного совпадения.";
    }
  } catch (error) {
    if (current()) voiceStatus.textContent = error instanceof RangeError ? error.message :
      "Не удалось обработать профиль. Проверьте библиотеку и запись.";
  }
}

function setupProfiles(doc, turns, ids) {
  const panel = ui["voice-profiles"];
  panel.hidden = !profilesEnabled || !!doc.masked || !ids.length || !state.file;
  resetVoice();
  participant.replaceChildren();
  clipMenu.replaceChildren();
  voiceName.value = "";
  if (panel.hidden) return;
  for (const id of ids) participant.add(new Option(doc.names[id] || "Говорящий "+id,id));
  const choose = () => {
    const id = Number(participant.value);
    const clips = voiceClips(doc,turns,id);
    clipMenu.replaceChildren();
    for (const c of clips) clipMenu.add(new Option(stamp(c.start)+" – "+stamp(c.end)+(c.channel?" · канал "+c.channel:"")));
    const clip = () => clips[clipMenu.selectedIndex];
    voiceName.value = doc.names[id] || "";
    resetVoice();
    if (!clips.length) voiceStatus.textContent = "Нужна отдельная реплика от двух секунд.";
    clipMenu.onchange = resetVoice;
    ui["hear-profile"].onclick = () => playFrom(clip().start,clip().end);
    ui["save-voice"].onclick = () => processVoice(true,clip());
    ui["match-voice"].onclick = () => processVoice(false,clip());
  };
  participant.onchange = choose;
  panel.ontoggle = () => panel.open ? choose() : resetVoice();
  if (panel.open) choose();
}
