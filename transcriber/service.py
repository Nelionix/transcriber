"""Сервисный слой: полный конвейер транскрибации и сохранение Markdown."""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import hashlib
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
from .recovery import Block, Journal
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
    sound: audio.Sound = dataclasses.field(default_factory=audio.Sound)
    overlaps: tuple[tuple[float, float], ...] = ()
    _pending: Journal | None = dataclasses.field(default=None, repr=False, compare=False)

    def finish_export(self) -> None:
        """Acknowledge publication of all outputs before disposing of checkpoints."""
        if self._pending:
            try:
                self._pending.clear()
                self._pending = None
            except OSError:
                logger.warning("Не удалось удалить контрольные точки")


def _peaks(samples: np.ndarray, columns: int = 1024) -> tuple[float, ...]:
    """По одному пику на столбец, без копирования всей записи."""
    if not len(samples):
        return ()
    indexes = np.arange(0, len(samples), (len(samples) + columns - 1) // columns)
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
        self._runnable = threading.Event()
        self._runnable.set()
        self.blocks = 0
        self.reused = 0
        self.processed_s = 0.0

    def pause(self, paused: bool) -> bool:
        with self._lock:
            if self._committing or self.event.is_set():
                return False
            if paused:
                self._runnable.clear()
            else:
                self._runnable.set()
            return True

    def cancel(self) -> bool:
        with self._lock:
            if self._committing:
                return False
            self.event.set()
            self._runnable.set()
            return True

    def check(self) -> None:
        self._runnable.wait()
        if self.event.is_set():
            raise Cancelled("Обработка отменена")

    def begin_commit(self) -> None:
        while True:
            self.check()
            with self._lock:
                if self._runnable.is_set() and not self.event.is_set():
                    self._committing = True
                    return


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
        channels: int = 2,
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
                fraction = (channel - 1 + fraction) / channels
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
    ) -> Block:
        fn = self._diarize_fn
        if fn is None:
            self._engine.warm_up()
            if not getattr(self._engine, "diarization_ready", False):
                note = getattr(self._engine, "diarization_error", None) or (
                    "Говорящие не определены. Проверьте модели разделения говорящих."
                )
                return Block(
                    segments=self._recognize(waveform, vad, duration, report, control),
                    count=None,
                    note=note,
                )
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
            return Block(segments=segments, count=None, note="Не удалось разделить говорящих. Проверьте расшифровку.")
        control.check()
        if not dia.turns or not dia.num_speakers:
            return Block(segments=segments, count=None, note="Говорящие не определены. Проверьте запись.")
        assigned = diarize.assign_speakers(segments, dia)
        note = None
        if any(s.speaker is None for s in assigned):
            note = "Для части текста говорящий не определен. Проверьте эти фрагменты."
        if requested and requested != dia.num_speakers:
            note = f"Запрошено говорящих: {requested}. Найдено: {dia.num_speakers}."
        overlaps = diarize.overlap_intervals(dia.turns)
        if overlaps:
            note = ((note or "") + " Обнаружены возможные наложения голосов.").strip()
        return Block(segments=assigned, count=dia.num_speakers, note=note, overlaps=tuple(overlaps))

    def _process_block(
        self,
        samples: np.ndarray,
        vad_id: str,
        duration: float,
        report: Callable[[float], None],
        control: Control,
        channel_mode: bool,
        use_speakers: bool,
        requested: int | None,
    ) -> Block:
        count: int | None = None
        if channel_mode:
            # Never mix caller and callee before recognition.
            segments = []
            for channel in range(1, samples.shape[1] + 1):
                segments.extend(
                    self._recognize(
                        np.ascontiguousarray(samples[:, channel - 1]),
                        vad_id,
                        duration,
                        report,
                        control,
                        channel=channel,
                        channels=samples.shape[1],
                    )
                )
            count = samples.shape[1]
        else:
            wave = samples.reshape(-1) if samples.shape[1] == 1 else samples.mean(axis=1)
            del samples
            if use_speakers and requested != 1:
                block = self._with_speakers(
                    wave, vad_id, duration, report, control, requested
                )
                control.check()
                return block
            segments = self._recognize(wave, vad_id, duration, report, control)
            count = 1 if use_speakers else None
        control.check()
        overlaps = diarize.overlap_intervals(segments) if channel_mode else []
        return Block(segments=segments, count=count, note=None, overlaps=tuple(overlaps))

    def transcribe(
        self,
        audio_bytes: audio.Media,
        *,
        resume: bool = False,
        defer_cleanup: bool = False,
        sound: audio.Sound | None = None,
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
        if audio.size(audio_bytes) > settings.max_upload_bytes:
            raise ValueError(f"Файл больше {limit_text(settings.max_upload_bytes)}")
        vad_id = settings.vad if vad is None else vad
        if vad_id not in settings.vad_options:
            raise ValueError(f"Неизвестный детектор речи: {vad_id}")
        use_times = settings.timestamps if timestamps is None else timestamps
        use_speakers = settings.speakers if speakers is None else speakers
        separate = bool(sound and sound.channel == "separate")
        use_speakers = use_speakers or separate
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

        journal = (
            Journal(
                settings.data_dir,
                audio_bytes,
                (
                    "1.10",
                    *((sound,) if sound and sound != audio.Sound() else ()),
                    settings.model,
                    settings.precision,
                    vad_id,
                    use_speakers,
                    requested,
                    settings.channel_split,
                    settings.chunk_seconds,
                    settings.max_pcm_bytes,
                ),
                settings.recovery_password,
            )
            if resume
            else None
        )
        total = 0
        voices = diarize.Voices(settings, requested)
        channel_mode = False
        count = None
        notes: list[str] = []
        overlaps: list[tuple[float, float]] = []
        segments: list[Segment] = []
        rate = settings.sample_rate
        last_progress = 0.02
        report(last_progress)
        peak_parts = []
        reader = audio.stream(
            audio_bytes,
            seconds=settings.chunk_seconds,
            limit=settings.max_pcm_bytes,
            cancel=control.event,
            sound=sound,
        )
        with contextlib.closing(reader):
            for samples, estimate in audio.speech_blocks(reader):
                control.check()
                offset = total / rate
                span = len(samples) / rate
                if total == 0:
                    channel_mode = separate or bool(
                        use_speakers
                        and requested in (None, 2)
                        and settings.channel_split
                        and audio.is_channel_split(samples, rate)
                    )

                def update(
                    part: float,
                    start: float = offset,
                    length: float = span,
                    expected: float = estimate,
                ) -> None:
                    nonlocal last_progress
                    if expected > 0:
                        last_progress = max(
                            last_progress,
                            min(0.98, 0.02 + 0.96 * (start + part * length) / expected),
                        )
                        report(last_progress)

                block = None
                checksum = ""
                if journal:
                    checksum = hashlib.sha256(samples.data).hexdigest()
                    block = journal.read(total, checksum)
                if block is None:
                    block = self._process_block(
                        samples,
                        vad_id,
                        span,
                        update,
                        control,
                        channel_mode,
                        use_speakers,
                        requested,
                    )
                    if journal:
                        journal.write(total, checksum, block)
                else:
                    control.reused += 1
                if (
                    block.count
                    and not channel_mode
                    and requested != 1
                    and (total or estimate > span or span >= settings.chunk_seconds - 3)
                ):
                    block.segments = voices.match(samples, block.segments)
                    block.count = max(block.count, voices.count)
                if block.count:
                    count = max(count or 0, block.count)
                if block.note and block.note not in notes:
                    notes.append(block.note)
                overlaps.extend((offset + a, offset + b) for a, b in block.overlaps)
                for seg in block.segments:
                    if not offset:
                        segments.append(seg)
                        continue
                    words = tuple(
                        dataclasses.replace(word, start=offset + word.start, end=offset + word.end)
                        for word in seg.words
                    )
                    segments.append(
                        dataclasses.replace(
                            seg, start=offset + seg.start, end=offset + seg.end, words=words
                        )
                    )
                columns = min(1024, max(1, round(span * 4096 / estimate))) if estimate > 0 else 32
                values = _peaks(samples, columns)
                peak_parts.append((offset, span, values))
                total += len(samples)
                control.blocks += 1
                control.processed_s = total / rate
                update(1.0)
                control.check()
        duration = total / rate
        if control.blocks > 1:
            if use_speakers and not channel_mode and requested != 1:
                notes.append(
                    "Метки голосов между блоками приблизительны. Проверьте их перед экспортом."
                )
            merged = np.zeros(1024)
            for offset, span, values in peak_parts:
                indices = (
                    (offset + np.arange(len(values)) * span / len(values)) * 1024 / duration
                ).astype(int)
                np.maximum.at(merged, np.minimum(indices, 1023), values)
            peaks = tuple(merged.tolist())
        else:
            peaks = peak_parts[0][2]
        note = " ".join(notes) or None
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
        result = Transcript(
            _pending=journal,
            overlaps=tuple(overlaps),
            sound=sound or audio.Sound(),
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
        if not defer_cleanup:
            result.finish_export()
        report(1.0)
        return result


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
