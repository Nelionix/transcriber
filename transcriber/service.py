"""Сервисный слой: полный конвейер транскрибации и сохранение Markdown."""

from __future__ import annotations

import concurrent.futures
import dataclasses
import logging
import pathlib
import re
import threading
import time
import unicodedata
from collections.abc import Callable

import numpy as np

from . import audio, diarize, markdown
from .config import Settings, limit_text
from .diarize_process import DiarizeProcessWorker
from .engine import Engine
from .paragraphs import Paragraph, Segment, group_paragraphs
from .storage import save_document

logger = logging.getLogger("transcriber")


@dataclasses.dataclass(slots=True)
class Transcript:
    """Результат транскрибации одного файла."""

    title: str
    text: str
    markdown: str
    paragraphs: list[Paragraph]
    duration_s: float
    elapsed_s: float
    saved_path: pathlib.Path | None
    model: str
    precision: str
    vad: str
    speakers_enabled: bool = False
    num_speakers: int | None = None
    speaker_shares: dict[int, float] = dataclasses.field(default_factory=dict)
    channel_mode: bool = False
    speakers_note: str | None = None
    timestamps: bool = False
    peaks: tuple[float, ...] = ()


def _peaks(samples: np.ndarray) -> tuple[float, ...]:
    """По одному пику на столбец, без копирования всей записи."""
    if not len(samples):
        return ()
    indexes = np.arange(0, len(samples), (len(samples) + 1023) // 1024)
    high = np.maximum.reduceat(samples, indexes, axis=0)
    low = np.minimum.reduceat(samples, indexes, axis=0)
    values = np.maximum(high, -low).reshape(len(indexes), -1).max(axis=1)
    return tuple(round(float(x), 4) for x in values)


class Cancelled(RuntimeError):
    """Cancellation acknowledged before publication."""


class Control:
    """Exactly one of cancellation or publication wins."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._committing = False

    def cancel(self) -> bool:
        with self._lock:
            if self._committing:
                return False
            self.event.set()
            return True

    def check(self) -> None:
        if self.event.is_set():
            raise Cancelled("Обработка отменена")

    def begin_commit(self) -> None:
        with self._lock:
            self.check()
            self._committing = True


def _unique_path(directory: pathlib.Path, stem: str, text: str) -> pathlib.Path:
    return save_document(directory / f"{stem}.md", text, unique=True)


class Transcriber:
    """Конвейер: байты аудио -> Markdown-файл."""

    def __init__(
        self,
        settings: Settings,
        engine: Engine | None = None,
        diarize_fn: Callable[..., diarize.Diarization] | None = None,
        diarize_in_process: bool | None = None,
    ) -> None:
        self._settings = settings
        self._engine = engine if engine is not None else Engine(settings)
        # Шов для тестов: подмена функции разделения говорящих.
        self._diarize_fn = diarize_fn
        # По умолчанию разделение говорящих идет в рабочем процессе
        # (модели не конкурируют за GIL с распознаванием); подмененная
        # функция для тестов по умолчанию остается в потоках.
        self._in_process = (
            diarize_in_process if diarize_in_process is not None else diarize_fn is None
        )
        self._worker: DiarizeProcessWorker | None = None
        # Рабочий процесс используем только с настоящим движком Engine:
        # подменный движок из тестов не переносим в дочерний процесс.
        self._owns_engine = engine is None or isinstance(engine, Engine)

    @property
    def engine(self) -> Engine:
        """Движок распознавания."""
        return self._engine

    def activate(self, settings: Settings, engine: Engine) -> None:
        """Сменить готовый движок между заданиями, сохранив процесс диаризации."""
        self._settings = settings
        self._engine = engine

    def _get_worker(self) -> DiarizeProcessWorker:
        """Ленивый рабочий процесс; подмененная функция идет в процесс как есть."""
        if self._worker is None:
            fn = self._diarize_fn if self._diarize_fn is not None else None
            # Оставляем часть ресурсов для параллельного распознавания речи.
            base = self._settings.threads if self._settings.threads is not None else 4
            worker_settings = dataclasses.replace(self._settings, threads=max(1, base - 1))
            self._worker = DiarizeProcessWorker(worker_settings, fn)
        return self._worker

    def close(self) -> None:
        """Остановить рабочий процесс разделения говорящих (при наличии)."""
        if self._worker is not None:
            self._worker.close()
            self._worker = None

    def _recognize(
        self,
        waveform: np.ndarray,
        vad: str,
        duration: float,
        report: Callable[[float], None],
        control: Control,
        *,
        channel: int | None = None,
    ) -> list[Segment]:
        result = []
        control.check()
        for seg in self._engine.iter_segments(
            waveform, sample_rate=self._settings.sample_rate, vad=vad
        ):
            control.check()
            fraction = min(1.0, seg.end / max(duration, 0.001))
            if channel is not None:
                seg = dataclasses.replace(seg, speaker=channel)
                fraction = (channel - 1 + fraction) / 2
            result.append(seg)
            report(0.02 + 0.96 * fraction)
        return result

    def _with_speakers(
        self,
        waveform: np.ndarray,
        vad: str,
        duration: float,
        report: Callable[[float], None],
        control: Control,
        requested: int | None,
    ) -> tuple[list[Segment], int | None, str | None]:
        fn = self._diarize_fn
        if fn is None:
            self._engine.warm_up()
            if not getattr(self._engine, "diarization_ready", False):
                note = getattr(self._engine, "diarization_error", None) or (
                    "Говорящие не определены. Проверьте модели разделения говорящих."
                )
                return self._recognize(waveform, vad, duration, report, control), None, note
            fn = self._engine.diarize

        control.check()
        use_process = self._in_process and (self._diarize_fn is not None or self._owns_engine)
        pool = None
        if use_process:
            future = self._get_worker().submit(
                waveform,
                num_speakers=requested,
                threshold=self._settings.diarization_threshold,
                timeout_s=max(600.0, 4.0 * duration + 120.0),
                cancel=control.event,
            )
        else:
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            future = pool.submit(fn, waveform, num_speakers=requested)
        try:
            segments = self._recognize(waveform, vad, duration, report, control)
        except BaseException:
            if use_process:
                self.close()
            raise
        finally:
            if pool:
                pool.shutdown(wait=False)
        try:
            try:
                dia = future.result()
            except Exception:
                control.check()
                # Only injected, explicitly retryable functions may run in this process.
                if not use_process or self._diarize_fn is None:
                    raise
                dia = self._diarize_fn(waveform, num_speakers=requested)
        except Exception:
            control.check()
            logger.exception("Ошибка разделения говорящих")
            return segments, None, "Не удалось разделить говорящих. Проверьте расшифровку."
        control.check()
        if not dia.turns or not dia.num_speakers:
            return segments, None, "Говорящие не определены. Проверьте запись."
        assigned = diarize.assign_speakers(segments, dia)
        note = None
        if any(s.speaker is None for s in assigned):
            note = "Для части текста говорящий не определен. Проверьте эти фрагменты."
        if requested and requested != dia.num_speakers:
            note = f"Запрошено говорящих: {requested}. Найдено: {dia.num_speakers}."
        return assigned, dia.num_speakers, note

    def transcribe(
        self,
        audio_bytes: bytes,
        *,
        filename: str,
        vad: str | None = None,
        timestamps: bool | None = None,
        speakers: bool | None = None,
        num_speakers: int | None = None,
        save: bool = True,
        progress: Callable[[float], None] | None = None,
        control: Control | None = None,
    ) -> Transcript:
        """Process a recording. The caller owns persistence if save=False."""
        started = time.perf_counter()
        settings = self._settings
        control = control or Control()
        control.check()
        if len(audio_bytes) > settings.max_upload_bytes:
            raise ValueError(f"Файл больше {limit_text(settings.max_upload_bytes)}")
        vad_id = settings.vad if vad is None else vad
        if vad_id not in settings.vad_options:
            raise ValueError(f"Неизвестный детектор речи: {vad_id}")
        use_times = settings.timestamps if timestamps is None else timestamps
        use_speakers = settings.speakers if speakers is None else speakers
        requested = settings.num_speakers if num_speakers is None else num_speakers
        if requested is not None and (
            isinstance(requested, bool)
            or not isinstance(requested, int)
            or not 1 <= requested <= settings.max_speakers
        ):
            raise ValueError(f"Число говорящих должно быть от 1 до {settings.max_speakers}")

        def report(fraction: float) -> None:
            if progress:
                try:
                    progress(fraction)
                except Exception:
                    logger.warning("Ошибка в обработчике прогресса", exc_info=True)

        samples = audio.decode_channels(
            audio_bytes, limit=settings.max_pcm_bytes, cancel=control.event
        )
        duration = audio.duration_s(samples, settings.sample_rate)
        peaks = _peaks(samples)
        report(0.02)
        control.check()
        channel_mode = (
            use_speakers
            and requested in (None, 2)
            and settings.channel_split
            and audio.is_channel_split(samples, settings.sample_rate)
        )
        note = None
        count: int | None = None
        if channel_mode:
            # Never mix caller and callee before recognition.
            segments = []
            for channel in (1, 2):
                segments.extend(
                    self._recognize(
                        np.ascontiguousarray(samples[:, channel - 1]),
                        vad_id,
                        duration,
                        report,
                        control,
                        channel=channel,
                    )
                )
            count = 2
        else:
            wave = samples.reshape(-1) if samples.shape[1] == 1 else samples.mean(axis=1)
            del samples
            if use_speakers and requested != 1:
                segments, count, note = self._with_speakers(
                    wave, vad_id, duration, report, control, requested
                )
            else:
                segments = self._recognize(wave, vad_id, duration, report, control)
                count = 1 if use_speakers else None
        control.check()
        shares = diarize.speaker_shares(segments, count) if count else {}
        labels = bool(count and count > 1)
        paragraphs = group_paragraphs(
            segments,
            pause_s=settings.paragraph_pause_s,
            max_s=settings.paragraph_max_s,
            split_on_speaker=labels,
        )
        if not paragraphs:
            note = "Речь не обнаружена."
        title = _title_from_filename(filename)
        document = markdown.render_markdown(
            title,
            paragraphs,
            duration_s=duration,
            model=markdown.model_label(settings.model, settings.precision),
            vad=vad_id,
            timestamps=use_times,
            speakers=use_speakers,
            num_speakers=count,
            speaker_shares=shares,
        )
        if note:
            document += f"\n> {note}\n"
        text = "\n\n".join(
            (f"{markdown.format_timestamp(p.start)} " if use_times else "")
            + markdown.paragraph_text(p, labels=labels)
            for p in paragraphs
        )
        control.begin_commit()
        out_path = _unique_path(settings.data_dir, title, document) if save else None
        report(1.0)
        return Transcript(
            title=title,
            text=text,
            markdown=document,
            paragraphs=paragraphs,
            duration_s=duration,
            peaks=peaks,
            elapsed_s=time.perf_counter() - started,
            saved_path=out_path,
            model=settings.model,
            precision=settings.precision,
            vad=vad_id,
            speakers_enabled=use_speakers,
            num_speakers=count,
            speaker_shares=shares,
            channel_mode=channel_mode,
            speakers_note=note,
            timestamps=use_times,
        )


# Зарезервированные имена устройств Windows: стем нельзя оставлять как есть.
_RESERVED_DEVICE_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        "CONIN$",
        "CONOUT$",
    }
)


def _title_from_filename(filename: str) -> str:
    """Имя файла без пути и расширения, безопасное на exFAT и NTFS.

    Убираем управляющие символы (категория Cc, включая CR/LF/NUL), кавычки
    и обратные слеши, заменяем запрещенные на exFAT/NTFS символы
    ``: * ? < > |`` на «_», схлопываем пробелы, убираем крайние точки и
    пробелы; стем из зарезервированных имен устройств Windows получает
    префикс «_»; ограничиваем длину 120 знаками.
    """
    stem = pathlib.Path(filename.replace("\\", "/")).stem
    cleaned = "".join(ch for ch in stem if unicodedata.category(ch) != "Cc")
    cleaned = cleaned.replace('"', "_").replace("\\", "_")
    for ch in ":*?<>|":
        cleaned = cleaned.replace(ch, "_")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(". ")
    if cleaned.split(".", 1)[0].upper() in _RESERVED_DEVICE_NAMES:
        cleaned = "_" + cleaned
    return cleaned[:120].encode("utf-8")[:240].decode("utf-8", "ignore").rstrip(". ") or "запись"
