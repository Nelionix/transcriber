"use strict";

function renderConversation(doc) {
  const turns = doc.paragraphs.map((p,i) => ({...p,i}))
    .filter(p=>p.speaker && p.end > p.start).sort((a,b)=>a.start-b.start);
  const ids = [...new Set(turns.map(p=>p.speaker))].sort((a,b)=>a-b);
  ui.conversation.hidden = !ids.length;
  if (!ids.length) return;
  const canvas = ui.timeline;
  canvas.height = ids.length * 38;
  const ctx = canvas.getContext("2d");
  const styles = getComputedStyle(canvas);
  const palette = Array.from({length:6}, (_, i) => styles.getPropertyValue("--voice-"+i).trim());
  const totals = new Map(), ends = new Map();
  const duration = turns.reduce((d,t)=>Math.max(d,t.end),0);
  let gaps = 0, silence = 0, interruptions = 0, end = 0;
  for (const p of turns) {
    const id = p.speaker;
    if (end && p.start-end >= 0.5) { gaps++; silence += p.start-end; }
    if ([...ends].some(([n,t])=>n!==id && t-p.start >= 0.2)) interruptions++;
    const last = ends.get(id)||0;
    totals.set(id, (totals.get(id)||0)+Math.max(0,p.end-Math.max(last,p.start)));
    ends.set(id,Math.max(last,p.end));
    end = Math.max(end,p.end);
    ctx.fillStyle = palette[id%6];
    ctx.fillRect(p.start/duration*1000, ids.indexOf(id)*38+4, Math.max(2,(p.end-p.start)/duration*1000),30);
  }
  ui["talk-stats"].textContent = "Паузы от 0,5 с — "+gaps+" ("+formatSeconds(silence)+") · Возможные перебивания от 0,2 с — "+interruptions;
  canvas.onclick = event => {
    const id = ids[Math.floor(event.offsetY/canvas.clientHeight*ids.length)];
    const time = event.offsetX/canvas.clientWidth*duration;
    const turn = turns.find(t=>t.speaker===id && t.end>=time);
    if (turn) focusCue(turn.i);
  };
  const from = ui["voice-from"], to = ui["voice-to"];
  for (const el of [from,to,ui["talk-list"]]) el.replaceChildren();
  for (const id of ids) {
    const label = doc.names[id] || "Говорящий "+id;
    const button = document.createElement("button");
    button.textContent = label+" · "+formatSeconds(totals.get(id));
    button.dataset.voice = String(id%6);
    button.onclick = ()=>focusCue(turns.find(t=>t.speaker===id).i);
    ui["talk-list"].append(button);
    for (const el of [from,to]) el.add(new Option(label,String(id)));
  }
  ui["merge-voices"].hidden = ids.length<2;
  from.selectedIndex = ids.length-1;
  ui["join-voices"].onclick = () => {
    const src = Number(from.value), dst = Number(to.value);
    if (src===dst || !confirm("Перенести все реплики выбранного участника?")) return;
    const remaining = ids.filter(n=>n!==src);
    for (const p of doc.paragraphs) if (p.speaker) {
      p.speaker = remaining.indexOf(p.speaker===src?dst:p.speaker)+1;
      p.manualSpeaker = true;
    }
    doc.names = Object.fromEntries(remaining.map((id,i)=>[i+1,doc.names[id]||"Говорящий "+id]));
    doc.num_speakers = remaining.length;
    setupNames(doc);
    documentChanged("Объединение участников");
    renderLines();
  };
}
