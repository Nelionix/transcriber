"""Настройки приложения."""

from __future__ import annotations

import dataclasses
import os
import pathlib


def _cpu_threads() -> int:
    """Respect CPU affinity and the cgroup v2 CPU limit in containers."""
    limit = min(4, os.cpu_count() or 1)
    try:
        limit = min(limit, len(os.sched_getaffinity(0)))
        quota, period = pathlib.Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max" and int(period) > 0:
            limit = min(limit, max(1, int(quota) // int(period)))
    except (AttributeError, OSError, ValueError):
        pass
    return max(1, limit)


@dataclasses.dataclass(frozen=True, slots=True)
class Settings:
    """Иммутабельные настройки транскрибатора."""

    model: str = "gigaam-v3-e2e-rnnt"
    precision: str = "fp32"  # "fp32" | "fp16" | "int8" | "int4"
    vad: str = "silero-vad"  # "silero-vad" | "gigaam-vad"
    vad_options: tuple[str, ...] = ("silero-vad", "gigaam-vad")
    # Минимальная длительность тишины между отрезками речи в миллисекундах.
    vad_min_silence_ms: int = 800
    models_dir: pathlib.Path = pathlib.Path("models")
    data_dir: pathlib.Path = pathlib.Path("data")
    recovery_password: str = dataclasses.field(default="", repr=False)
    private: bool = False
    offline: bool = False
    retention: int = 0
    device: str = "cpu"
    memory_mib: int = 0
    idle_minutes: int = 0
    host: str = "127.0.0.1"
    port: int = 7641
    timestamps: bool = False
    paragraph_pause_s: float = 2.0
    paragraph_max_s: float = 40.0
    speakers: bool = True
    # При значении None число говорящих определяется автоматически.
    num_speakers: int | None = None
    diarization_threshold: float = 0.9
    # Папка весов разделения говорящих (сегментация + эмбеддинги, 34 МБ).
    diarization_dir: pathlib.Path = pathlib.Path("models/diarization")
    # В звонках с независимыми каналами распознавать каждый канал отдельно.
    channel_split: bool = True
    # Верхняя граница ручного числа говорящих (проверка в service и web).
    max_speakers: int = 20
    max_upload_bytes: int = 8192 * 1024**2
    chunk_seconds: int = 120
    max_pcm_bytes: int = 512 * 1024**2
    sample_rate: int = 16000
    threads: int | None = dataclasses.field(default_factory=_cpu_threads)
    # Сколько секунд при остановке сервера дожидаться выполняющегося задания,
    # прежде чем прервать его (файл результата либо полный, либо отсутствует).
    shutdown_grace_s: float = 10.0


def limit_text(max_bytes: int) -> str:
    """Человекочитаемый текст лимита размера: «2 ГБ», «500 МБ», «10 байт»."""
    gb = max_bytes / 1024**3
    if gb >= 1 and gb == int(gb):
        return f"{int(gb)} ГБ"
    mb = max_bytes / 1024**2
    if mb == int(mb):
        return f"{int(mb)} МБ"
    return f"{max_bytes} байт"
