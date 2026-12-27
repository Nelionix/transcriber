"use strict";

(() => {
  const panel = elements.relief;
  const toggle = elements["relief-enabled"];
  const canvas = elements["relief-canvas"];
  const ctx = canvas.getContext("2d");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const key = "transcriber.relief";
  let visible = false, timeout, frame;
  let points = [], width, height, ink;
  if (!ctx) {
    panel.hidden = toggle.parentElement.hidden = true;
    return;
  }

  // Precompute the perspective grid. Only two offsets change over time.
  function layout() {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    if (!width || !height) return;
    const dark = document.documentElement.dataset.theme === "dark";
    ink = getComputedStyle(canvas).color;
    const scale = Math.min(2,Math.max(1.5,devicePixelRatio));
    canvas.width = Math.round(width*scale);
    canvas.height = Math.round(height*scale);
    ctx.setTransform(scale,0,0,scale,0,0);
    const small = width <= 768;
    const step = Math.max(width/380,small ? 3.58 : 4.7);
    const depth = small ? 216 : 190;
    points = [];
    for (let row=0; row<62; row++) {
      const v = row/61, pitch = step*(.88+.34*v);
      for (let x=-54*v; x<width; x+=pitch) {
        if (x<0) continue;
        const u=x/width, a=9*u+3.1*v+.38, b=5.35*u-7.8*v+.34;
        const ridge=41*Math.sin(a)+34*Math.sin(b)+10*Math.cos(17.2*u-6.3*v+.7);
        const light=.5-.5*Math.cos(a+.2);
        points.push({
          x, y:.33+.89*v-ridge/depth,
          drift:.071*Math.cos(a)-.039*Math.cos(b),
          swell:.035*Math.sin(b)-.018*Math.sin(a),
          r:(.59+.38*v+.08*Math.sin(a))*(small ? 1 : 1.14),
          alpha:(.135+.54*light)*(.81+.19*Math.sin(b))*(.60+.40*Math.sin(Math.PI*v))*(dark ? 1 : .8)
        });
      }
    }
    refresh();
  }

  function paint(time) {
    const angle = reduced.matches ? 0 : time*2*Math.PI/32000;
    const wave = Math.sin(angle), swell = Math.sin(2*angle);
    ctx.clearRect(0,0,width,height);
    ctx.fillStyle = ink;
    for (const p of points) {
      const y = p.y+wave*p.drift+swell*p.swell;
      if (y<0 || y>1) continue;
      const t = Math.min(1,6*y);
      ctx.globalAlpha = p.alpha*t*t*(3-2*t);
      ctx.beginPath();
      ctx.arc(p.x,y*height,p.r,0,2*Math.PI);
      ctx.fill();
    }
    if (!reduced.matches) timeout = setTimeout(()=>{ frame = requestAnimationFrame(paint); },50);
  }
  function refresh() {
    clearTimeout(timeout);
    cancelAnimationFrame(frame);
    if (!panel.hidden && visible && !document.hidden && width && height) {
      frame = requestAnimationFrame(paint);
    }
  }
  function apply() {
    panel.hidden = !toggle.checked;
    refresh();
  }
  if (!confidential) {
    try { toggle.checked = localStorage.getItem(key)!=="off"; } catch { /* Session only. */ }
  }
  toggle.onchange = () => {
    apply();
    if (!confidential) {
      try { localStorage.setItem(key,toggle.checked ? "on" : "off"); } catch { /* Session only. */ }
    }
  };
  const narrow = matchMedia("(max-width: 36rem)");
  function place() {
    // Keep the landscape in view below the recorder on narrow screens.
    const underRecorder = narrow.matches && !elements.studio.hidden && !state.file && !isBusy(state.status);
    if (underRecorder && panel.previousElementSibling!==elements.dropzone) elements.dropzone.after(panel);
    else if (!underRecorder && panel.parentElement!==document.body) document.body.append(panel);
  }
  narrow.addEventListener("change",place);
  const position = new MutationObserver(place);
  position.observe(elements.studio,{attributes:true,attributeFilter:["hidden"]});
  position.observe(document.body,{attributes:true,attributeFilter:["data-state"]});
  place();
  new IntersectionObserver(([entry])=>{
    visible = entry.isIntersecting;
    refresh();
  }).observe(canvas);
  new ResizeObserver(layout).observe(panel);
  new MutationObserver(layout).observe(document.documentElement,{attributes:true,attributeFilter:["data-theme"]});
  document.addEventListener("visibilitychange",refresh);
  reduced.addEventListener("change",refresh);
  apply();
})();
