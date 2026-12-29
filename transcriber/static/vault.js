"use strict";

const sealId = "__vault__";
const voiceId = ":voice-profiles:";
let masterKey, seal, locked = false, idleAt = 0;
const utf = new TextEncoder();
const vaultLocked = () => locked;
const fresh = n => crypto.getRandomValues(new Uint8Array(n));
function b64(bytes) {
  let s="";
  for(let i=0;i<bytes.length;i+=16384) s+=String.fromCharCode(...bytes.subarray(i,i+16384));
  return btoa(s);
}
const bytesOf = s => Uint8Array.from(atob(s),c=>c.charCodeAt(0));
async function derive(password,salt) {
  if (password.length<12 || !crypto.subtle) throw Error();
  const raw=await crypto.subtle.importKey("raw",utf.encode(password),"PBKDF2",false,["deriveKey"]);
  return crypto.subtle.deriveKey({name:"PBKDF2",hash:"SHA-256",iterations:600000,salt:bytesOf(salt)},
    raw,{name:"AES-GCM",length:256},false,["encrypt","decrypt"]);
}
async function encryptItem(key,item) {
  const iv=fresh(12);
  const buffer=await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:utf.encode(item.id)},key,utf.encode(JSON.stringify(item)));
  return {id:item.id,iv:b64(iv),data:b64(new Uint8Array(buffer))};
}
async function decryptItem(key,item) {
  const buffer=await crypto.subtle.decrypt({name:"AES-GCM",iv:bytesOf(item.iv),additionalData:utf.encode(item.id)},key,bytesOf(item.data));
  const result=JSON.parse(new TextDecoder().decode(buffer));
  if (result.id!==item.id) throw Error();
  return result;
}
async function replaceLibrary(items) {
  const db=await database();
  return new Promise((resolve,reject)=>{
    const tx=db.transaction("docs","readwrite");
    const store=tx.objectStore("docs");
    store.clear();
    for(const item of items) store.add(item);
    tx.oncomplete=resolve;
    tx.onabort=()=>reject(tx.error);
  });
}
function serialized(action) {
  if(confidential) return Promise.reject(Error());
  if(!navigator.locks) return Promise.reject(Error("Нужен защищённый контекст"));
  return navigator.locks.request("transcriber.library",action);
}
function reportVault(msg) {ui["vault-info"].textContent=msg;}
const setting = key => "transcriber.vault." + key;
async function syncSeal() {
  const saved=await rawStore("get",sealId);
  if(saved?.salt!==seal?.salt) { masterKey=null; clearProfiles(); }
  seal=saved;
  locked=!!seal && !masterKey;
  if(locked) {
    ui.vault.open=true;
    reportVault("Введите пароль для доступа.");
    throw Error();
  }
}
// Keep read, revision check and write inside the same cross-tab lock.
class DocumentConflict extends Error {}
function changeDocument(id, change) {
  return serialized(async()=>{
    await syncSeal();
    if(id===voiceId || id===sealId) throw Error();
    const row=await rawStore("get",id);
    const current=row && (seal ? await decryptItem(masterKey,row) : row);
    const item=change(current);
    if(!item) return rawStore("delete",id);
    await rawStore("put",seal?await encryptItem(masterKey,item):item);
    return item;
  });
}
function library(method,value) {
  return serialized(async()=>{
    await syncSeal();
    const rows=method==="getAll" ? await rawStore("getAll") : [await rawStore("get",value)];
    const items=[];
    const days=Number(localStorage.getItem(setting("days")));
    for(const row of rows) {
      if(!row || row.id===sealId || row.id===voiceId) continue;
      const item=seal ? await decryptItem(masterKey,row) : row;
      if(days>0 && Date.now()-item.date>days*86400000) await rawStore("delete",row.id);
      else items.push(item);
    }
    const size=new Blob([JSON.stringify(rows)]).size;
    if(method==="getAll") reportVault((seal?"Открыто · AES-256-GCM":"Без шифрования")+" · "+items.length+" док. · "+fileSize(size));
    return method==="getAll" ? items : items[0];
  });
}
function touchLibrary() {idleAt=Date.now()+Number(ui["idle-lock"].value)*60000;}
async function openVault(archive) {
  const password=ui.master.value;
  ui.master.value="";
  try {
    await serialized(async()=>{
      const rows=await rawStore("getAll");
      const header=archive ? archive.find(row=>row.id===sealId) : rows.find(row=>row.id===sealId);
      if(archive && (!header || rows.length)) throw Error();
      const salt=header ? header.salt : b64(fresh(16));
      const key=await derive(password,salt);
      let result=header;
      if(header) {
        if((await decryptItem(key,header)).format!==1) throw Error();
        if(archive) {
          for(const row of archive) {
            if(row===header) continue;
            const item=await decryptItem(key,row);
            if(!/^[a-zA-Z0-9_-]+$/.test(item.id)||!Array.isArray(item.doc.paragraphs)) throw Error();
          }
          await replaceLibrary(archive);
        }
      } else {
        if(!confirm("Зашифровать библиотеку? Без этого пароля восстановить тексты невозможно.")) return;
        result={...await encryptItem(key,{id:sealId,format:1}),salt};
        const encrypted=[result];
        for(const row of rows) encrypted.push(await encryptItem(key,row));
        await replaceLibrary(encrypted);
      }
      seal=result;
      masterKey=key;
      locked=false;
      touchLibrary();
    });
    await showLibrary();
  } catch { reportVault("Проверьте пароль и архив. Импорт возможен только в пустую библиотеку, без установленного пароля."); }
}
ui.unlock.onclick=()=>openVault(null);
ui["import-vault"].onchange=async event=>{
  const file=event.target.files[0];
  event.target.value="";
  if(!file) return;
  try { await openVault(JSON.parse(await file.text())); }
  catch { reportVault("Архив не прочитан."); }
};
ui.backup.onclick=async()=>{
  try {
    await serialized(async()=>{
      await syncSeal();
      if(!masterKey) throw Error();
      saveBlob(new Blob([JSON.stringify((await rawStore("getAll")).filter(row=>row.id!==voiceId))]),"Transcriber.vault");
    });
  } catch {reportVault("Сначала защитите или откройте библиотеку.");}
};
async function lockLibrary() {
  if(!masterKey) return;
  await serialized(async()=>{
    locked=true;
    resetAssistant();
    clearProfiles();
    masterKey=null;
    ui.library.replaceChildren();
    ui.master.value="";
    rememberActive(null);
    sessionSet("recent",null);
    if(state.result?.stored) {
      state.result=null;
      state.jobId=null;
      clearBatch();
      releaseFile();
      location.reload();
    } else showLibrary();
  });
}
ui.lock.onclick=lockLibrary;
ui.erase.onclick=async()=>{
  if(!canLeave() || !confirm("Удалить всю библиотеку браузера, голосовые профили, словарь, настройки и шаблоны? Удаление необратимо.")) return;
  await serialized(async()=>{
    await replaceLibrary([]);
    clearProfiles();
    updates?.postMessage({voices:true});
    await storeAudio("clear");
    for(const area of [sessionStorage,localStorage]) {
      for(const key of Object.keys(area)) if(key.startsWith("transcriber.")) area.removeItem(key);
    }
    location.reload();
  });
};
if(!confidential) {
  for(const name of ["idle-lock","days"]) {
    const field=ui[name];
    try {field.value=localStorage.getItem(setting(name)) || field.value;} catch {}
    field.onchange=()=>{
      if(name==="days" && Number(field.value) && !confirm("Удалять документы старше выбранного срока при чтении библиотеки?")) {
        field.value=localStorage.getItem(setting(name)) || "0";return;
      }
      localStorage.setItem(setting(name),field.value);
      touchLibrary();
      showLibrary();
    };
  }
  for(const event of ["pointerdown","keydown","input"]) window.addEventListener(event,touchLibrary);
  setInterval(()=>{if(masterKey && Date.now()>=idleAt) lockLibrary();},5000);
}
