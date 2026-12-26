"use strict";

const mic=elements;
let meterSession, copyAudio=false, chunkNumber=0, copyChain=Promise.resolve();
mic.safety.hidden=confidential;
if(navigator.mediaDevices?.getDisplayMedia) mic.device.add(new Option("Звук вкладки или экрана","display"));
mic.devices.onclick=async()=>{
  try {
    const stream=await navigator.mediaDevices.getUserMedia({audio:true});
    stream.getTracks().forEach(t=>t.stop());
    const all=await navigator.mediaDevices.enumerateDevices();
    for(const item of all.filter(d=>d.kind==="audioinput")) {
      if(![...mic.device.options].some(o=>o.value===item.deviceId))
        mic.device.add(new Option(item.label || "Микрофон",item.deviceId));
    }
  } catch {mic["mic-hint"].textContent="Проверьте доступ к микрофону.";}
};
mic.device.onchange=()=>{
  mic["record-btn"].lastChild.textContent=mic.device.value==="display"?" Записать звук экрана":" Записать с микрофона";
};
async function captureSource() {
  const id=mic.device.value;
  if(id!=="display") return navigator.mediaDevices.getUserMedia({audio:id?{deviceId:{exact:id}}:true});
  const capture=await navigator.mediaDevices.getDisplayMedia({audio:true,video:true});
  capture.getVideoTracks().forEach(t=>t.stop());
  if(!capture.getAudioTracks().length) throw Error();
  return new MediaStream(capture.getAudioTracks());
}

async function startMonitor(stream) {
  mic.monitor.hidden=false;
  mic["live-text"].textContent="";
  mic.clip.textContent="";
  stream.getAudioTracks()[0].onended=()=>{if(stream===state.recorderStream) stopRecording();};
  copyAudio=!confidential && mic["safety-copy"].checked;
  chunkNumber=0;
  if(copyAudio) storeAudio("clear");
  const session=meterSession={pending:0,chain:Promise.resolve()};
  try {
    const ctx=session.context=new AudioContext({sampleRate:16000});
    await ctx.audioWorklet.addModule("/static/meter.js");
    if(meterSession!==session) return;
    const node=new AudioWorkletNode(ctx,"speech-meter",{processorOptions:{seconds:Number(mic.delay.value)}});
    const source=ctx.createMediaStreamSource(stream);
    source.connect(node).connect(ctx.destination);
    node.port.onmessage=({data})=>{
      if(session!==meterSession) return;
      if(data.peak!==undefined) {
        mic.level.value=data.peak;
        if(data.peak>=.99) mic.clip.textContent="Перегрузка · Уменьшите усиление.";
      }
      if(!data.pcm || !mic.streaming.checked) return;
      if(session.pending>=3) {mic.clip.textContent="Предпросмотр отстаёт. Расшифруйте полную запись после остановки.";return;}
      session.pending++;
      session.chain=session.chain.then(async()=>{
        if(session!==meterSession) return;
        const response=await fetch("/api/live",{method:"POST",body:data.pcm});
        if(!response.ok) throw Error();
        const {text}=await response.json();
        if(session===meterSession && text) {
          const box=mic["live-text"];
          box.append(text+" ");
          box.scrollTop=box.scrollHeight;
        }
      }).catch(()=>{if(session===meterSession) mic.clip.textContent="Фрагмент пропущен. Запись продолжается.";})
        .finally(()=>session.pending--);
    };
    await ctx.resume();
  } catch {mic.clip.textContent="Живой текст недоступен. Запись продолжается.";}
}
function endMonitor() {
  meterSession?.context?.close().catch(()=>{});
  meterSession=null;
  mic.monitor.hidden=true;
  mic["live-text"].textContent="";
}
function storeAudio(method,value) {
  if(confidential) return;
  copyChain=copyChain.then(()=>new Promise((resolve,reject)=>{
    const req=indexedDB.open("transcriber.recording",1);
    req.onupgradeneeded=()=>req.result.createObjectStore("chunks");
    req.onerror=reject;
    req.onsuccess=()=>{
      const db=req.result;
      const tx=db.transaction("chunks",method==="getAll"?"readonly":"readwrite");
      const store=tx.objectStore("chunks");
      const op=method==="put"?store.put(value.blob,value.number):store[method]();
      tx.oncomplete=()=>{db.close();resolve(op.result);};
      tx.onabort=()=>{db.close();reject(tx.error);};
    };
  })).catch(()=>{
    copyAudio=false;
    mic["mic-hint"].textContent=mic.clip.textContent="Копия записи недоступна. Проверьте место в браузере.";
  });
  return copyChain;
}
function backupChunk(blob) {
  if(copyAudio) storeAudio("put",{blob,number:chunkNumber++});
}
mic.retrieve.onclick=async()=>{
  const parts=await storeAudio("getAll");
  if(!parts?.length) {mic["mic-hint"].textContent="Копия не найдена.";return;}
  const type=parts[0].type;
  chooseFiles([new File(parts,"Восстановлено."+(type.includes("mp4")?"m4a":"webm"),{type})]);
};
mic["clear-audio"].onclick=async()=>{
  if(confirm("Удалить копию аудио из браузера?")) await storeAudio("clear");
};
