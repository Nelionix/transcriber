"use strict";

const soundLabels = {
  noise: "Шумоподавление", hum: "Подавление гула", room: "Смягчение эха",
  quiet: "Тихая речь", normalize: "Выравнивание громкости"
};
const players = [elements["before-sample"], elements["after-sample"]];
let soundRequest;
for (const [key, title] of Object.entries(soundLabels)) {
  const label = document.createElement("label");
  const field = document.createElement("select");
  field.name = key;
  field.append(new Option("По профилю", ""), new Option("Вкл.", "on"), new Option("Выкл.", "off"));
  label.append(title, field);
  elements.effects.append(label);
}
for (const player of [...players, audio]) {
  player.addEventListener("play", () => {
    for (const other of [...players, audio]) if (other !== player) other.pause();
  });
}

function soundOptions() {
  const settings = {profile:elements.profile.value, track:Number(elements.track.value), channel:elements.channel.value};
  for (const field of elements.effects.querySelectorAll("select")) {
    if (field.value) settings[field.name] = field.value === "on";
  }
  return settings;
}

function resetSound(newFile) {
  soundRequest?.abort();
  soundRequest = null;
  elements.analyze.disabled = false;
  elements["sound-report"].textContent = "";
  elements.samples.hidden = true;
  for (const player of players) {
    player.pause();
    if (player.src) URL.revokeObjectURL(player.src);
    player.removeAttribute("src");
    player.load();
  }
  if (newFile && !batch.length) elements.track.replaceChildren(new Option("Первая", "1"));
}

elements.sound.addEventListener("change", event => {
  if (event.target.matches("input,select")) { resetSound(false); updateControls(state.status); }
});
elements.analyze.onclick = async () => {
  if (!state.file || isBusy(state.status)) return;
  resetSound(false);
  const controller = soundRequest = new AbortController();
  const report = elements["sound-report"];
  const options = soundOptions();
  const form = new FormData();
  form.append("file", state.file);
  form.append("sound", JSON.stringify(options));
  report.textContent = "Проверяем дорожку…";
  elements.analyze.disabled = true;
  elements["transcribe-btn"].disabled = true;
  try {
    const response = await fetch("/api/audio?full=" + elements["full-audio"].checked,
      {method:"POST", body:form, signal:controller.signal});
    const result = await response.json();
    if (controller.signal.aborted) return;
    if (!response.ok) throw new Error(result.error);
    elements.track.replaceChildren(...result.tracks.map((t, i) => new Option(
      [i+1, t.codec_name, t.sample_rate + " Гц", t.channels + " кан.", t.tags?.language].filter(Boolean).join(" · "), String(i+1))));
    elements.track.value = String(options.track);
    const profiles = Array.from(elements.profile.options);
    const title = profiles.find(o => o.value === result.profile)?.text;
    const applied = result.effects.map(key => soundLabels[key]).join(", ");
    const channels = result.channels.map((c,i) => {
      const label = result.channels.length === 2 ? ["Левый", "Правый"][i] : "Канал "+(i+1);
      return label+" "+c.rms_db+" дБFS"+(c.issues.length ? " — "+c.issues.join(", ") : "")+".";
    });
    const target = {left:"левый",right:"правый",both:"как в записи"}[result.channel];
    report.textContent = [
      result.full ? "Вся дорожка проверена." : "Проверено начало записи.",
      result.checked_s + " с · RMS " + result.rms_db + " дБFS · пик " + result.peak_db + " дБFS.",
      ...channels,
      options.channel === "auto" ? "Автовыбор — "+target+"." : "",
      result.reduction_db ? "Шумоподавление до "+result.reduction_db+" дБ." : "",
      ...result.notes, options.profile === "auto" ? "Выбран профиль «" + title + "»." : "",
      applied || "Фильтры отключены."
    ].filter(Boolean).join(" ");
    for (const [i, sample] of [result.before, result.after].entries()) {
      const bytes = Uint8Array.from(atob(sample), c => c.charCodeAt(0));
      players[i].src = URL.createObjectURL(new Blob([bytes], {type:"audio/wav"}));
    }
    elements.samples.hidden = false;
  } catch (error) {
    if (!controller.signal.aborted) report.textContent = error.message || "Не удалось проверить звук";
  } finally {
    if (soundRequest === controller) {
      soundRequest = null;
      elements.analyze.disabled = false;
      updateControls(state.status);
    }
  }
};
