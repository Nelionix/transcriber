"""Fixed speech processing profiles, shared by preview, CLI and recognition."""

import math
from typing import Literal, get_args

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

Profile = Literal["original", "auto", "dictation", "watch", "meeting", "phone", "street", "studio"]
Channel = Literal["both", "left", "right", "mix", "separate"]
PROFILES = get_args(Profile)
CHANNELS = get_args(Channel)
PRESETS = {
    "original": set(),
    "dictation": {"noise", "normalize"},
    "watch": {"noise", "normalize", "quiet", "hum"},
    "meeting": {"normalize", "room", "quiet", "hum"},
    "phone": {"noise", "quiet"},
    "street": {"noise", "normalize", "hum"},
    "studio": {"normalize"},
}
EFFECTS = {
    "hum": "highpass=f=75,bandreject=f=100:t=h:w=6,bandreject=f=120:t=h:w=6",
    "noise": "afftdn=nr=10:nf=-35:tn=1",
    "room": "agate=threshold=0.012:ratio=1.6:attack=4:release=145:range=0.35",
    "quiet": "acompressor=threshold=0.06:ratio=3:attack=8:release=150:makeup=2.5",
    "normalize": "dynaudnorm=f=250:g=9:p=0.9:m=8:r=0.12:b=1",
}


class Sound(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    profile: Profile = "original"
    track: int = Field(default=1, ge=1, le=128)
    channel: Channel = "both"
    noise: bool | None = None
    hum: bool | None = None
    room: bool | None = None
    quiet: bool | None = None
    normalize: bool | None = None

    def filters(self, profile: str) -> dict[str, str]:
        return {
            key: value
            for key, value in EFFECTS.items()
            if (key in PRESETS[profile] if getattr(self, key) is None else getattr(self, key))
        }


def measure(pcm: np.ndarray, rate: int) -> dict:
    """Measure the selected channels without cancellation from phase inversion."""
    samples = np.nan_to_num(pcm.astype(np.float64), posinf=1, neginf=-1)
    peak = float(np.max(np.abs(samples)))
    frames = len(samples) // 1600
    power = samples**2
    rms = math.sqrt(float(power.mean()))
    floor = (
        float(np.percentile(np.sqrt(power[: frames * 1600].reshape(frames, -1).mean(axis=1)), 15))
        if frames
        else 0
    )
    notes = []
    if samples.shape[1] == 2:
        levels = 10 * np.log10(np.maximum(power.mean(axis=0), 1e-12))
        difference = abs(levels[0] - levels[1])
        if difference >= 10:
            louder = "левый" if levels[0] > levels[1] else "правый"
            notes.append(
                f"В начале записи {louder} канал громче на {difference:.0f} дБ. "
                "Перед выбором канала проверьте, где слышна речь."
            )
    if peak < 0.0001:
        notes.append("В начале записи тишина. Проверьте дорожку и канал.")
    elif rms < 0.025:
        notes.append("Низкая громкость. Попробуйте усиление тихой речи.")
    if float((np.abs(samples) >= 0.999).mean()) > 0.001:
        notes.append("Возможна перегрузка микрофона. Проверьте громкие участки.")
    if floor > 0.012:
        notes.append("Высокий фоновый уровень. Сравните результат с шумоподавлением.")
    if rate and rate <= 12000:
        suggested = "phone"
    elif peak < 0.0001:
        suggested = "original"
    elif floor > 0.012:
        suggested = "street"
    elif rms < 0.025:
        suggested = "watch"
    elif floor < 0.002:
        suggested = "studio"
    else:
        suggested = "dictation"
    return dict(
        rms_db=round(20 * math.log10(max(rms, 1e-6)), 1),
        peak_db=round(20 * math.log10(max(peak, 1e-6)), 1),
        suggested=suggested,
        notes=notes,
    )
