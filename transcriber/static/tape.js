"use strict";

(() => {
  const ui = elements;
  const mobile = matchMedia("(max-width: 36rem)");
  const motion = matchMedia("(prefers-reduced-motion: no-preference)");
  const play = ui["play-key"], mark = ui["mark-key"];
  let frame, marker = null, clip = null, live = false;
  function clock(time) {
    return Math.floor(time/3600) + ":" + formatSeconds(Math.floor(time%3600));
  }
  function draw() {
    cancelAnimationFrame(frame);
    if (!mobile.matches || ui.studio.hidden || document.hidden) return;
    const t = live ? (performance.now()-state.recordStart)/1000 : audio.currentTime;
    const stamp = clock(t);
    if (ui.counter.textContent !== stamp) ui.counter.textContent = stamp;
    const angle = motion.matches ? t*75%360 : 0;
    ui.supply.setAttribute("transform", "rotate("+(angle-41)+")");
    ui.takeup.setAttribute("transform", "rotate("+(angle+6)+")");
    ui.scrub.max = live ? (Math.floor(t/60)+1)*60 : Number.isFinite(audio.duration) ? audio.duration : Math.max(1,t);
    ui.scrub.value = t;
    ui.scrub.setAttribute("aria-valuetext",stamp);
    if (live || !audio.paused) frame = requestAnimationFrame(draw);
  }
  function update() {
    const busy = isBusy(state.status);
    const recording = state.status === "recording";
    if (recording && !live || state.file !== clip && !live) marker = null;
    live = recording;
    clip = state.file;
    const ready = !!clip && !busy;
    ui["mic-key"].disabled = busy || ui["record-btn"].hidden;
    ui["open-key"].disabled = busy;
    ui["stop-key"].disabled = !live && !ready;
    play.disabled = !ready;
    play.setAttribute("aria-label",audio.paused ? "Воспроизвести" : "Пауза");
    ui["play-shape"].setAttribute("d",audio.paused ? "M7 2L26 14L7 26Z" : "M6 4h5v20H6zM17 4h5v20h-5z");
    ui.scrub.disabled = !ready || !Number.isFinite(audio.duration);
    mark.disabled = !ready && !live;
    mark.setAttribute("aria-pressed",String(marker!==null));
    ui["goto-mark"].hidden = marker===null || !ready;
    if (marker!==null) ui["goto-mark"].textContent = "К метке  " + clock(marker);
    draw();
  }
  ui["open-key"].onclick = () => ui["pick-btn"].click();
  ui["mic-key"].onclick = () => ui["record-btn"].click();
  ui["stop-key"].onclick = () => {
    if (live) stopRecording();
    else { audio.pause(); audio.currentTime = 0; draw(); }
  };
  play.onclick = () => {
    if (audio.paused) audio.play().catch(()=>setStatus("Браузер не смог воспроизвести файл."));
    else audio.pause();
  };
  mark.onclick = () => {
    marker = live ? (performance.now()-state.recordStart)/1000 : audio.currentTime;
    update();
  };
  ui["goto-mark"].onclick = () => { audio.currentTime = marker; draw(); };
  ui.scrub.oninput = () => { audio.currentTime = Number(ui.scrub.value); draw(); };
  for (const event of ["play","pause","durationchange","seeked","emptied"]) audio.addEventListener(event,update);
  mobile.addEventListener("change",update);
  document.addEventListener("visibilitychange",update);
  const observer = new MutationObserver(update);
  observer.observe(document.body,{attributes:true,attributeFilter:["data-state"]});
  observer.observe(ui.studio,{attributes:true,attributeFilter:["hidden"]});
  update();
})();
