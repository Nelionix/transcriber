"""Fixed speech processing profiles, shared by preview, CLI and recognition."""

import math
from typing import Literal, get_args

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

Profile = Literal[
    "original", "auto", "dictation", "watch", "meeting", "phone", "street", "studio"
]
Channel = Literal["auto", "both", "left", "right", "mix", "separate"]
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

    def filters(self, profile: str, reduction_db: int | None = None) -> dict[str, str]:
        return {
            key: f"afftdn=nr={reduction_db}:tn=1"
            if key == "noise" and reduction_db
            else value
            for key, value in EFFECTS.items()
            if (
                key in PRESETS[profile]
                if getattr(self, key) is None
                else getattr(self, key)
            )
        }


def _db(value: float) -> float:
    return round(20 * math.log10(max(value, 1e-6)), 1)


class Levels:
    """Accumulate per-channel levels and a fixed-size 100 ms RMS histogram."""

    def __init__(self, channels: int):
        self.samples = 0
        self.energy = np.zeros(channels)
        self.peak = np.zeros(channels)
        self.clipped = np.zeros(channels)
        self.invalid = np.zeros(channels)
        self.cross = 0.0
        self.hist = np.zeros((channels, 121), dtype=np.int64)

    def add(self, pcm: np.ndarray) -> None:
        if not len(pcm):
            return
        self.samples += len(pcm)
        self.invalid += (~np.isfinite(pcm)).sum(axis=0)
        clean = np.nan_to_num(pcm.astype(np.float64), posinf=1, neginf=-1)
        absolute = np.abs(clean)
        self.peak = np.maximum(self.peak, absolute.max(axis=0))
        self.clipped += (absolute >= 0.999).sum(axis=0)
        if clean.shape[1] == 2:
            self.cross += float((clean[:, 0] * clean[:, 1]).sum())
        energy = clean * clean
        self.energy += energy.sum(axis=0)
        frames = len(pcm) // 1600
        if frames:
            means = energy[: frames * 1600].reshape(frames, 1600, -1).mean(axis=1)
            bins = np.clip(-10 * np.log10(np.maximum(means, 1e-12)), 0, 120).astype(int)
            for i, row in enumerate(self.hist):
                row += np.bincount(bins[:, i], minlength=121)

    def result(self, rate: int, auto_channel: bool = False) -> dict:
        if not self.samples:
            raise ValueError("Нет звука для анализа")
        levels = [_db(math.sqrt(e / self.samples)) for e in self.energy]
        notes = []
        channels = []
        for i, db in enumerate(levels):
            issues = []
            if self.invalid[i]:
                issues.append("некорректные отсчёты")
            if self.peak[i] < 0.0001:
                issues.append("тишина")
            elif db < -40:
                issues.append("тихий сигнал")
            if self.clipped[i] / self.samples > 0.001:
                issues.append("возможна перегрузка микрофона")
            channels.append(
                dict(
                    rms_db=db,
                    peak_db=_db(float(self.peak[i])),
                    clipped_pct=round(float(self.clipped[i]) * 100 / self.samples, 3),
                    issues=issues,
                )
            )

        choice = "both"
        if len(levels) == 2:
            loud = int(levels[1] > levels[0])
            correlation = self.cross / max(1e-12, math.sqrt(float(self.energy.prod())))
            if abs(levels[0] - levels[1]) >= 10:
                notes.append(
                    f"Разница между каналами {abs(levels[0] - levels[1]):.0f} дБ."
                )
            # Keep both speakers even at different volumes. Only discard a channel
            # when it is silent, invalid, or the two signals are near-duplicates.
            bad = [bool(self.invalid[i] or self.peak[i] < 0.0001) for i in range(2)]
            selected = None
            if bad[0] != bad[1]:
                selected = int(bad[0])
            elif correlation < -0.94:
                notes.append("Противофаза. При сведении в моно речь может исчезнуть.")
                selected = loud
            if abs(correlation) > 0.88:
                clean = int(self.clipped[1] < self.clipped[0])
                if (
                    self.clipped[1 - clean] > self.samples * 0.001
                    and not self.clipped[clean]
                ):
                    selected = clean
            if selected is not None:
                choice = ("left", "right")[selected]

        keep = (
            [0 if choice == "left" else 1]
            if auto_channel and choice != "both"
            else list(range(len(levels)))
        )
        rms = math.sqrt(float(self.energy[keep].mean()) / self.samples)
        peak = float(self.peak[keep].max())
        hist = self.hist[keep].sum(axis=0)
        floor_db = (
            -int(np.searchsorted(hist.cumsum(), hist.sum() * 0.85))
            if hist.sum()
            else -120
        )
        if peak < 0.0001:
            notes.append("Тишина. Проверьте дорожку и канал.")
            suggested = "original"
        elif rate and rate <= 12000:
            suggested = "phone"
        elif rms < 0.025:
            notes.append("Низкая громкость. Попробуйте усиление тихой речи.")
            suggested = "watch"
        elif floor_db > -39:
            notes.append(
                "Высокий фоновый уровень. Сравните результат с шумоподавлением."
            )
            suggested = "street"
        elif floor_db < -54:
            suggested = "studio"
        else:
            suggested = "dictation"
        reduction = 6 if floor_db < -48 else 10 if floor_db < -35 else 14
        return dict(
            rms_db=_db(rms),
            peak_db=_db(peak),
            noise_floor_db=floor_db,
            suggested=suggested,
            suggested_channel=choice,
            channels=channels,
            reduction_db=reduction,
            notes=notes,
        )


def measure(pcm: np.ndarray, rate: int) -> dict:
    levels = Levels(pcm.shape[1])
    levels.add(pcm)
    return levels.result(rate)
