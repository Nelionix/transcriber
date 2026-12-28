"""Run each installed ASR variant in its own short-lived process."""

from __future__ import annotations

import multiprocessing
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import audio, catalog
from .config import Settings
from .engine import Engine


class Trial(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    variants: list[str] = Field(min_length=1, max_length=8)
    start: float = Field(default=0, ge=0)
    end: float | None = Field(default=None, gt=0)
    reference: str = Field(default="", max_length=32000)
    priority: Literal["speed", "memory", "accuracy"] = "speed"
    sound: audio.Sound = Field(default_factory=audio.Sound)
    vad: Literal["gigaam-vad", "silero-vad"] | None = None
    channel: Literal[1, 2, 3, 4, 5, 6, 7, 8] | None = None

    @model_validator(mode="after")
    def check_options(self) -> Self:
        if self.end is not None and self.end <= self.start:
            raise ValueError("Проверьте границы фрагмента")
        if self.priority == "accuracy" and not _words(self.reference):
            raise ValueError("Для оценки точности нужен эталон")
        return self


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower().replace("ё", "е"))


def wer(reference: str, text: str) -> float | None:
    """Exact word Levenshtein distance via Myers' bit-vector recurrence."""
    expected = _words(reference)
    if not expected:
        return None
    positions: dict[str, int] = {}
    for i, word in enumerate(expected):
        positions[word] = positions.get(word, 0) | 1 << i
    score = len(expected)
    top = 1 << (score - 1)
    pos, neg = -1, 0
    for word in _words(text):
        equal = positions.get(word, 0)
        vertical = equal | neg
        horizontal = (((equal & pos) + pos) ^ pos) | equal
        plus = neg | ~(horizontal | pos)
        minus = pos & horizontal
        score += bool(plus & top) - bool(minus & top)
        plus = (plus << 1) | 1
        minus <<= 1
        pos = minus | ~(vertical | plus)
        neg = plus & vertical
    return score / len(expected)


def _peak_mib() -> float:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("faults", wintypes.DWORD),
                ("peak", ctypes.c_size_t),
                ("remaining", ctypes.c_size_t * 7),
            ]

        counters = Counters()
        size = ctypes.sizeof(counters)
        counters.cb = size
        current = ctypes.windll.kernel32.GetCurrentProcess
        current.restype = wintypes.HANDLE
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
            wintypes.HANDLE(current()), ctypes.byref(counters), size
        ):
            raise OSError("Не удалось измерить память процесса")
        return counters.peak / 2**20
    import resource

    return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / (
        2**20 if sys.platform == "darwin" else 1024
    )


def _measure(settings: Settings, source: audio.Media, trial: Trial) -> dict[str, Any]:
    os.environ["HF_HUB_OFFLINE"] = "1"
    rate = settings.sample_rate
    engine = Engine(settings)
    engine.warm_up()
    units = []
    texts = []
    cursor = 0
    processed = 0
    seconds = 0.0
    start = int(trial.start * rate)
    end = int(trial.end * rate) if trial.end is not None else None
    for pcm, _ in audio.stream(
        source,
        sound=trial.sound.model_copy(update={"channel": "separate"}) if trial.channel else trial.sound,
        seconds=settings.chunk_seconds,
        limit=settings.max_pcm_bytes,
    ):
        offset = max(cursor, start)
        right = cursor + len(pcm)
        pcm = pcm[offset - cursor : None if end is None else max(0, end - cursor)]
        cursor = right
        if not len(pcm):
            continue
        if trial.channel and trial.channel > pcm.shape[1]:
            raise ValueError("Неверный канал")
        wave = pcm[:, trial.channel - 1].copy() if trial.channel else pcm.mean(axis=1)
        processed += len(wave)
        started = time.perf_counter()
        segments = list(engine.iter_segments(wave, sample_rate=rate))
        seconds += time.perf_counter() - started
        for seg in segments:
            texts.append(seg.text)
            for unit in seg.words or (seg,):
                units.append(
                    {
                        "start": unit.start + offset / rate,
                        "end": unit.end + offset / rate,
                        "text": unit.text,
                        "join": getattr(unit, "join", False),
                    }
                )
        if end is not None and cursor >= end:
            break
    if not processed:
        raise ValueError("Пустой фрагмент")
    peak = _peak_mib()
    text = " ".join(texts)
    return {
        "variant": settings.model + ":" + settings.precision,
        "seconds": seconds,
        "device": engine.device,
        "vad": settings.vad,
        "threads": settings.threads,
        "speed": processed / rate / max(seconds, 1e-6),
        "memory": peak,
        "wer": wer(trial.reference, text),
        "units": units,
    }


def run(settings: Settings, source: audio.Media, trial: Trial) -> dict[str, Any]:
    if audio.size(source) > settings.max_upload_bytes:
        raise ValueError("Файл слишком большой")
    targets = []
    for name in dict.fromkeys(trial.variants):
        model, _, precision = name.partition(":")
        entry = catalog.selected(model, precision)
        if not any(
            v["precision"] == precision and v["installed"]
            for v in entry.variants(settings.models_dir)
        ):
            raise ValueError(f"Сначала установите {name} в каталоге моделей")
        base = replace(settings, speakers=False, vad=trial.vad or settings.vad)
        targets.append(catalog.runtime_settings(base, model, precision))
    rows = []
    for target in targets:
        try:
            with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
                rows.append(pool.submit(_measure, target, source, trial).result())
        except (BrokenProcessPool, RuntimeError, OSError) as exc:
            raise ValueError(
                f"Не удалось выполнить замер {target.model}. Проверьте веса и память."
            ) from exc
    metric = "wer" if trial.priority == "accuracy" else trial.priority
    best = (max if metric == "speed" else min)(rows, key=lambda row: row[metric])
    return {"rows": rows, "recommended": best["variant"]}
