"use strict";

let reviewVersion = 0;
function resetReview() {
  reviewVersion++;
  ui.review.hidden = true;
  ui["redacted-lines"].replaceChildren();
  ui["mask-status"].textContent = "";
}
ui["mask-rules"].oninput = resetReview;
ui["cancel-mask"].onclick = resetReview;
ui["review-mask"].onclick = async () => {
  resetReview();
  const version = reviewVersion;
  const status = ui["mask-status"];
  status.textContent = "Проверяем реплики…";
  try {
    const source = state.result;
    const response = await postJSON("/api/replace", {
      document: exportDocument(), rules: ui["mask-rules"].value, redact: true
    });
    const data = await response.json();
    if (version !== reviewVersion) return;
    let count = 0;
    data.paragraphs.forEach((p,i) => {
      const row = document.createElement("label");
      const input = document.createElement("textarea");
      input.rows = Math.max(2,Math.ceil(p.text.length / 65));
      input.value = p.text;
      const changed = p.text !== source.paragraphs[i].text;
      if (changed) count++;
      row.append(stamp(p.start) + (changed ? " · Есть замены" : ""),input);
      ui["redacted-lines"].append(row);
    });
    ui.review.hidden = false;
    status.textContent = "Изменено реплик — " + count + ". Проверьте весь текст.";
  } catch (error) {
    if (version === reviewVersion) status.textContent = error.message;
  }
};

ui["apply-mask"].onclick = () => {
  if (ui.review.hidden || !canLeave()) return;
  const original = state.result;
  const inputs = ui["redacted-lines"].querySelectorAll("textarea");
  const paragraphs = original.paragraphs.map(({start,end,speaker},i) =>
    ({start,end,speaker,text:inputs[i].value,words:[]}));
  const {duration_s,model,num_speakers,timestamps} = original;
  releaseFile();
  rememberActive(null);
  state.jobId = "masked-" + crypto.getRandomValues(new Uint32Array(4)).join("-");
  ui.queue.hidden = true;
  showResult({title:"Обезличено",masked:true,paragraphs,duration_s,model,num_speakers,
    timestamps,elapsed_s:0,text:"",markdown:""});
  documentChanged();
  setStatus("Проверьте копию перед отправкой. Исходное задание осталось в истории.");
};
