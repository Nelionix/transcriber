"use strict";

function renderConversation(doc) {
  const turns = doc.paragraphs.map((p,i) => ({...p,i,speaker:p.speaker || (doc.num_speakers===1 ? 1 : null)}))
    .filter(p=>p.speaker && p.end > p.start).sort((a,b)=>a.start-b.start);
  const ids = [...new Set(turns.map(p=>p.speaker))].sort((a,b)=>a-b);
  ui.conversation.hidden = !ids.length;
  setupProfiles(doc, turns, ids);
  if (!ids.length) return;
  const canvas = ui.timeline;
  canvas.height = ids.length * 38;
  const ctx = canvas.getContext("2d");
  const styles = getComputedStyle(canvas);
  const palette = Array.from({length:6}, (_, i) => styles.getPropertyValue("--voice-"+i).trim());
  const totals = new Map(), ends = new Map(), starts = new Map(), entries = new Map();
  const duration = turns.reduce((d,t)=>Math.max(d,t.end),0);
  let gaps = 0, silence = 0, interruptions = 0, end = 0;
  for (const p of turns) {
    const id = p.speaker;
    if (end && p.start-end >= 0.5) { gaps++; silence += p.start-end; }
    const last = ends.get(id)||0;
    if (last<=p.start) {
      starts.set(id,p.start);
      if ([...ends].some(([n,t])=>n!==id && starts.get(n)<p.start && Math.min(t,p.end)-p.start>=0.2-1e-9)) {
        entries.set(id,(entries.get(id)||0)+1);
        interruptions++;
      }
    }
    totals.set(id, (totals.get(id)||0)+Math.max(0,p.end-Math.max(last,p.start)));
    ends.set(id,Math.max(last,p.end));
    end = Math.max(end,p.end);
    ctx.fillStyle = palette[id%6];
    ctx.fillRect(p.start/duration*1000, ids.indexOf(id)*38+4, Math.max(2,(p.end-p.start)/duration*1000),30);
  }
  const overlaps = doc.overlaps || [];
  const total = [...totals.values()].reduce((a,b)=>a+b,0);
  const stats = ["Паузы от 0,5 с — "+gaps+" ("+formatSeconds(silence)+")",
    "Возможные перебивания от 0,2 с — "+interruptions];
  const ranges = ui["overlap-range"];
  ranges.replaceChildren();
  ui["overlap-tools"].hidden = !overlaps.length;
  if (overlaps.length) {
    const seconds = overlaps.reduce((n,[a,b])=>n+b-a,0);
    stats.push("Одновременная речь — "+seconds.toFixed(1).replace(".",",")+" с");
    ctx.fillStyle = styles.getPropertyValue("--ink").trim();
    for (const [a,b] of overlaps) {
      ranges.add(new Option(stamp(a)+" · "+(b-a).toFixed(1).replace(".",",")+" с"));
      ctx.fillRect(a/duration*1000,0,Math.max(1,(b-a)/duration*1000),3);
    }
    ui["hear-overlap"].disabled = !state.file;
    ui["hear-overlap"].onclick = () => {
      const [a,b] = overlaps[ranges.selectedIndex];
      playFrom(Math.max(0,a-1),b+1);
    };
  }
  ui["talk-stats"].textContent = stats.join(" · ");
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
    button.textContent = label+" · "+formatSeconds(totals.get(id))+" · "+formatProgress(totals.get(id)/total);
    if (entries.has(id)) button.textContent += " · Возможных перебиваний — "+entries.get(id);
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
