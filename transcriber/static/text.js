"use strict";

// Keep anchors in the unedited part. Interpolate only inside changed spans.
function setCueText(p, value) {
  const old = p.words || [];
  const tokens = value.match(/\S+/gu) || [];
  p.text = value;
  p.checked = false;
  alternatives.delete(p);
  if (!old.length) return;
  const result = Array(tokens.length).fill(null);
  const key = text => text.toLowerCase().replace(/[.,!?;:«»…]/gu,"");
  let left = 0, right = tokens.length-1, last = old.length-1;
  function anchor(i,j) { result[i] = {...old[j], text:tokens[i]}; }
  while (left <= right && left <= last && key(tokens[left]) === key(old[left].text)) {
    anchor(left,left);
    left++;
  }
  while (left <= right && last >= left && key(tokens[right]) === key(old[last].text)) {
    anchor(right--,last--);
  }
  let cursor = left;
  for (let i=left; i<=right; i++) {
    for (let j=cursor; j<=Math.min(last,cursor+24); j++) {
      if (key(tokens[i]) === key(old[j].text)) {
        anchor(i,j);
        cursor = j+1;
        break;
      }
    }
  }
  for (let i=0; i<result.length;) {
    if (result[i]) { i++; continue; }
    let end = i+1;
    while (end < result.length && !result[end]) end++;
    const a = result[i-1]?.end ?? p.start;
    const step = Math.max(0,(result[end]?.start ?? p.end)-a)/(end-i);
    for (let j=i; j<end; j++) {
      result[j] = {text:tokens[j],start:a+(j-i)*step,end:a+(j-i+1)*step,estimated:true};
    }
    i = end;
  }
  p.words = result;
}

const numberWords = new Map();
for (const [first,step,words] of [
  [0,1,"ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать"],
  [20,10,"двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто"],
  [100,100,"сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот"]
]) words.split(" ").forEach((w,i) => numberWords.set(w, first+i*step));
numberWords.set("одна",1);
numberWords.set("одно",1);
numberWords.set("две",2);
const factors = new Map([["тысяча",1000],["тысячи",1000],["тысяч",1000],
  ["миллион",1000000],["миллиона",1000000],["миллионов",1000000]]);
const ordinals = "первое второе третье четвертое пятое шестое седьмое восьмое девятое десятое одиннадцатое двенадцатое тринадцатое четырнадцатое пятнадцатое шестнадцатое семнадцатое восемнадцатое девятнадцатое двадцатое".split(" ");
ordinals[29] = "тридцатое";
const ordinalDay = new Map();
ordinals.forEach((word,i) => {
  ordinalDay.set(word,i+1);
  ordinalDay.set(word === "третье" ? "третьего" : word.slice(0,-2)+"ого",i+1);
});
const months = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(" ");

function cardinal(words) {
  let total = 0, group = 0, limit = 1000, factor = Infinity;
  for (const word of words) {
    if (factors.has(word)) {
      const multiplier = factors.get(word);
      if (multiplier >= factor || (!group && (total || word !== "тысяча"))) return null;
      total += (group || 1)*multiplier;
      group = 0;
      factor = multiplier;
      limit = 1000;
    } else {
      const n = numberWords.get(word);
      if (n == null || n >= limit || (n === 0 && words.length > 1)) return null;
      group += n;
      limit = n >= 100 ? 100 : n >= 20 ? 10 : 0;
    }
  }
  return total+group;
}

function formatNumbers(value) {
  const lower = word => word.toLowerCase().replaceAll("ё","е");
  const parts = value.split(/(\s+|[\p{L}]+|\d+)/gu).filter(Boolean);
  for (let i=0; i<parts.length; i++) {
    const at = n => lower(parts[i+n] || "");
    const spaced = n => /^\s+$/u.test(at(n));
    const first = at(0);
    if (!/^[а-яё\d]+$/iu.test(first)) continue;
    if (/[-\p{L}\d]$/u.test(parts[i-1] || "")) continue;
    let end = 0, number = /^\d{1,9}$/.test(first) ? Number(first) : null;
    const words = [];
    while (words.length < 12 && (numberWords.has(at(end)) || factors.has(at(end)))) {
      words.push(at(end));
      const candidate = cardinal(words);
      if (candidate == null) { words.pop(); end -= 2; break; }
      number = candidate;
      if (!spaced(end+1) || !(numberWords.has(at(end+2)) || factors.has(at(end+2)))) break;
      end += 2;
    }
    const offset = words.length ? end+2 : 0;
    const ordinal = ordinalDay.get(at(offset));
    if (ordinal && (!offset || spaced(offset-1)) && spaced(offset+1)) {
      const suffix = at(offset+2);
      const n = (number || 0)+ordinal;
      if (months.includes(suffix) && n <= [31,29,31,30,31,30,31,31,30,31,30,31][months.indexOf(suffix)] && (!offset || ([20,30].includes(number) && ordinal < 10))) {
        number = n;
        end = offset;
      } else if (suffix === "года" && n >= 1000 && n <= 2999 && number % 10 === 0) {
        number = n;
        end = offset;
      }
    }
    if (number == null || /^[-\p{L}\d]/u.test(at(end+1))) continue;
    let output = String(number);
    if (spaced(end+1)) {
      const unit = at(end+2);
      if (/^(рубль|рубля|рублей|доллар|доллара|долларов|евро|фунт|фунта|фунтов|юань|юаня|юаней)$/u.test(unit)) {
        const currency = unit === "евро" ? "€" : unit.startsWith("руб") ? "₽" :
          unit.startsWith("фунт") ? "£" : unit.startsWith("юан") ? "¥" : "$";
        output = output.replace(/\B(?=(\d{3})+(?!\d))/g," ");
        end += 2;
        if (currency === "₽" && spaced(end+1)) {
          for (const length of [2,1]) {
            const tail = end+length*2;
            if (!spaced(tail+1) || !/^(копейка|копейки|копеек|копейку)$/u.test(at(tail+2))) continue;
            const fraction = length === 1 && /^\d{1,2}$/.test(at(tail)) ? Number(at(tail))
              : cardinal(Array.from({length}, (_,i) => at(end+2+i*2)));
            if (fraction != null && fraction >= 0 && fraction < 100) {
              output += ","+String(fraction).padStart(2,"0");
              end = tail+2;
              break;
            }
          }
        }
        output += " "+currency;
      } else if (months.includes(unit) && number > 0 && number <= 31) {
        output += " " + unit;
        end += 2;
      }
    }
    if (!end && !words.length && !ordinal) continue;
    parts.splice(i,end+1,output);
  }
  return parts.join("");
}

function cleanText(text) {
  if (ui.fillers.checked) {
    text = text.replace(/(?<![\p{L}-])(?:э{2,}|э(?:-э)+|м{3,}|эм+|как бы|ну вот|ну(?=,)|так сказать|в общем-то)(?![\p{L}-])[, ]*/giu,"")
      .replace(/ +([,.!?])/g,"$1").replace(/ {2,}/g," ").trim();
  }
  if (ui.duplicates.checked) text = text.replace(/(?<![\p{L}-])([\p{L}]+)(?:[, ]+\1(?![\p{L}-]))+/giu,"$1");
  return ui.numerals.checked ? formatNumbers(text) : text;
}

let proposals = [];
let found = -1;
function clearChanges() {
  proposals = [];
  found = -1;
  ui.matches.textContent = "";
  ui.changes.replaceChildren();
  ui.corrections.hidden = true;
}

function previewChanges(transform) {
  clearChanges();
  for (const [i,p] of cues().entries()) {
    const text = transform(p.text);
    if (text === p.text) continue;
    const row = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = true;
    const before = document.createElement("del"), after = document.createElement("ins");
    before.textContent = p.text;
    after.textContent = text || "Пустая реплика";
    row.append(box," " + stamp(p.start),before,after);
    ui.changes.append(row);
    proposals.push({i,box,text});
  }
  ui.matches.textContent = proposals.length ? "Изменится реплик — " + proposals.length + ". Снимите отметки с ненужных правок." : "Нет изменений.";
  ui.corrections.hidden = !proposals.length;
}

for (const id of ["find","substitute","fillers","duplicates","numerals"]) ui[id].oninput = clearChanges;
ui["accept-changes"].onclick = () => {
  const changes = proposals.filter(item => item.box.checked);
  for (const {i,text} of changes) setCueText(cues()[i],text);
  if (changes.length) {
    documentChanged("Массовая правка");
    renderLines();
  }
  clearChanges();
  ui.matches.textContent = "Изменено реплик — " + changes.length;
};
ui["reject-changes"].onclick = clearChanges;
ui["normalize-text"].onclick = () => previewChanges(cleanText);
ui["replace-all"].onclick = () => {
  if (!ui.find.value) { ui.matches.textContent = "Введите текст для поиска."; return; }
  const escaped = ui.find.value.replace(/[.*+?^\x24{}()|[\]\\]/g,"\\$&");
  const pattern = new RegExp(escaped,"giu");
  previewChanges(text => text.replace(pattern, () => ui.substitute.value));
};
ui["find-next"].onclick = () => {
  const text = ui.find.value.toLowerCase();
  if (!text) { ui.matches.textContent = "Введите текст для поиска."; return; }
  const list = [];
  for (const [i,p] of cues().entries()) {
    const line = p.text.toLowerCase();
    for (let pos=line.indexOf(text); pos>=0; pos=line.indexOf(text,pos+text.length)) list.push({i,pos});
  }
  if (!list.length) { ui.matches.textContent = "Совпадений нет."; return; }
  found = (found+1) % list.length;
  const {i,pos} = list[found];
  focusCue(i,true);
  rowAt(i).querySelector("textarea").setSelectionRange(pos,pos+text.length);
  ui.matches.textContent = "Совпадение " + (found+1) + " из " + list.length;
};
