"""Движок распознавания: GigaAM (onnx-asr) и TinyASR (WebAssembly)."""

from __future__ import annotations

import logging
import math
import re
import shutil
import threading
import time
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import replace
from itertools import accumulate
from typing import Any

import numpy as np

from . import catalog, diarize
from .config import Settings
from .paragraphs import Segment, Word

logger = logging.getLogger("transcriber")


class EngineError(RuntimeError):
    """Ошибка движка распознавания (сообщения — по-русски)."""


def _session_options(threads: int | None) -> Any:
    """Построить SessionOptions ONNX Runtime с заданным числом потоков.

    onnx-asr принимает sess_options в load_model/load_vad — это
    документированный способ настройки потоков.
    """
    if threads is None:
        return None
    import onnxruntime as rt

    rt.disable_telemetry_events()
    options = rt.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = threads
    return options


def _timed_words(result: Any) -> tuple[Word, ...]:
    """Map UTF-8 token strings to whole words without splitting subwords."""
    tokens = getattr(result, "tokens", None)
    times = getattr(result, "timestamps", None)
    ends = getattr(result, "end_timestamps", None)
    if not tokens or not times or len(times) != len(tokens):
        return ()
    scores = getattr(result, "logprobs", None)
    raw = "".join(tokens)
    if raw.split() != result.text.split() or not all(math.isfinite(x) for x in times):
        return ()
    offsets = list(accumulate(len(token) for token in tokens))
    words = []
    for match in re.finditer(r"\S+", raw):
        first = bisect_right(offsets, match.start())
        last = bisect_right(offsets, match.end() - 1)
        end = ends[last] if ends and len(ends) == len(tokens) else times[last] + 0.04
        start = min(result.end, result.start + max(0, times[first]))
        stop = min(result.end, max(start + 0.01, result.start + end))
        confidence = None
        if scores is not None and len(scores) == len(tokens):
            values = scores[first:last + 1]
            if values and all(isinstance(v, (int, float)) and math.isfinite(v) and v <= 0 for v in values):
                # Relative cue for proofreading, not a calibrated word error probability.
                confidence = round(math.exp(sum(values) / len(values)), 4)
        words.append(Word(start, stop, match.group(), confidence=confidence))
    return tuple(words)


class Engine:
    """Лениво загружает и кеширует модели ASR и VAD; потокобезопасен."""

    def __init__(self, settings: Settings, *, progress: catalog.Progress | None = None) -> None:
        self.progress = progress
        self._settings = settings
        self.used = time.monotonic()
        self.standby = False
        self.device = "cpu"
        self._asr: dict[tuple[str, str], Any] = {}
        self._vads: dict[str, Any] = {}
        self._loading = False
        self._ready = False
        self._lock = threading.Lock()
        self._loaded_event = threading.Event()
        self._diarizer: Any = None
        self._diarization_ready = False
        self._diarization_error: str | None = None

    @property
    def ready(self) -> bool:
        """Модели загружены и готовы к распознаванию."""
        return self._ready

    @property
    def loading(self) -> bool:
        """Идет загрузка моделей в данный момент."""
        return self._loading

    @property
    def diarization_ready(self) -> bool:
        """Модели разделения говорящих загружены и готовы."""
        return self._diarization_ready

    @property
    def diarization_error(self) -> str | None:
        """Сообщение о неудачной загрузке разделения говорящих или None."""
        return self._diarization_error

    def unload(self) -> None:
        """Only called under the server admission lock while no job is running."""
        with self._lock:
            self._asr.clear()
            self._vads.clear()
            self._diarizer = None
            diarize.clear_cache()
            self._loaded_event.clear()
            self.standby = True

    def warm_up(self) -> None:
        """Загрузить модели по умолчанию (идемпотентно, потокобезопасно)."""
        if self._loaded_event.is_set():
            return
        with self._lock:
            if self._loaded_event.is_set():
                return
            self._loading = True
            try:
                self._load_default()
                self._load_diarization()
            except Exception as exc:
                # A failed detector must not pin the ASR session until the next attempt.
                self._asr.clear()
                self._vads.clear()
                self._diarizer = None
                self._diarization_ready = False
                self._ready = False
                self.standby = False
                self._loading = False
                self._loaded_event.clear()
                msg = f"Не удалось загрузить модели: {exc}"
                raise EngineError(msg) from exc
            self._ready = True
            self.used = time.monotonic()
            self.standby = False
            self._loading = False
            self._loaded_event.set()
            logger.info("Модели загружены и готовы к работе")

    def _load_diarization(self) -> None:
        """Загрузить модели разделения говорящих; сбой не блокирует расшифровку."""
        if not self._settings.speakers:
            return
        if not any(
            (self._settings.diarization_dir / name).exists()
            for name in ("segmentation.onnx", "embedding.onnx")
        ):
            self._diarization_ready = False
            self._diarization_error = "Для разделения говорящих установите модели через каталог."
            return
        try:
            diarize.ensure_models(replace(self._settings, offline=True))
            # Only the worker instantiates native speaker sessions in normal use.
        except Exception as exc:
            # Разделение говорящих не обязательно для распознавания речи:
            # расшифровка продолжается без меток говорящих.
            self._diarizer = None
            self._diarization_ready = False
            self._diarization_error = (
                "Говорящие не определены: не удалось загрузить модели разделения говорящих."
            )
            logger.warning("Не удалось загрузить модели разделения говорящих: %s", exc)
            return
        self._diarization_ready = True
        self._diarization_error = None

    def diarize(
        self, waveform: np.ndarray, *, num_speakers: int | None = None
    ) -> diarize.Diarization:
        """Выполнить разделение говорящих; ошибка, если модели не готовы."""
        if not self._diarization_ready:
            msg = self._diarization_error or ("Модели разделения говорящих не загружены")
            raise diarize.DiarizationError(msg)
        if self._diarizer is None:
            self._diarizer = diarize.load_diarizer(replace(self._settings, offline=True))
        return diarize.run_diarization(
            self._diarizer,
            waveform,
            num_speakers=num_speakers,
            threshold=self._settings.diarization_threshold,
        )

    def _load_default(self) -> None:
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            raise EngineError("Требуются FFmpeg и ffprobe в PATH")
        logger.info(
            "Загрузка модели распознавания: %s (%s)", self._settings.model, self._settings.precision
        )
        if self._settings.model.startswith("tinyasr-"):
            if self._settings.device not in ("auto", "cpu"):
                raise EngineError("Для TinyASR выберите --device cpu или auto")
            asr = self._get_asr(self._settings.model, self._settings.precision)
            asr.recognize(np.zeros(self._settings.sample_rate, dtype=np.float32))
            return

        import onnxruntime as rt

        devices = {
            "cuda": "CUDAExecutionProvider",
            "directml": "DmlExecutionProvider",
            "cpu": "CPUExecutionProvider",
        }
        choices = list(devices) if self._settings.device == "auto" else [self._settings.device]
        for device in choices:
            try:
                if devices[device] not in rt.get_available_providers():
                    raise EngineError(f"В ONNX Runtime отсутствует {devices[device]}")
                self.device = device
                asr = self._get_asr(self._settings.model, self._settings.precision)
                asr.recognize(np.zeros(self._settings.sample_rate, dtype=np.float32))
                if device != "cpu":
                    session = getattr(asr.asr, "_encoder", None) or getattr(asr.asr, "_model", None)
                    if session is None or session.get_providers()[0] != devices[device]:
                        raise EngineError(f"Не удалось активировать {device}")
                logger.info("Устройство ASR %s, потоков %s", device, self._settings.threads)
                break
            except Exception:
                self._asr.clear()
                if device == choices[-1]:
                    raise
                logger.info("Устройство %s недоступно, пробую следующее", device)
        self._get_vad(self._settings.vad)

    def _get_asr(self, model: str, precision: str) -> Any:
        key = (model, precision)
        if key in self._asr:
            return self._asr[key]

        path = catalog.ensure_weights(
            replace(self._settings, model=model, precision=precision, offline=True), self.progress
        )
        entry = catalog.selected(model, precision)
        if entry.version == "tinyasr":
            from .tinyasr import TinyASR

            vad = catalog.ensure_detector(replace(self._settings, offline=True), "silero-vad")
            self._asr[key] = TinyASR(path, entry, vad / "silero_vad.onnx")
            return self._asr[key]
        import onnx_asr

        sess = _session_options(self._settings.threads or 1)
        providers = ["CPUExecutionProvider"]
        if self.device == "directml":
            sess.enable_mem_pattern = False
            providers.insert(0, "DmlExecutionProvider")
        elif self.device == "cuda":
            providers.insert(0, "CUDAExecutionProvider")
        try:
            loaded = onnx_asr.load_model(
                model,
                path=str(path),
                quantization=None if precision == "fp32" else precision,
                providers=providers,
                sess_options=sess,
            )
        except Exception as exc:
            msg = f"Не удалось загрузить модель {model} ({precision}): {exc}"
            raise EngineError(msg) from exc
        self._asr[key] = loaded
        return loaded

    def _get_vad(self, vad: str) -> Any:
        if vad in self._vads:
            return self._vads[vad]
        if vad not in self._settings.vad_options:
            msg = f"Неизвестный детектор речи: {vad}"
            raise ValueError(msg)
        import onnx_asr

        path = catalog.ensure_detector(replace(self._settings, offline=True), vad)
        try:
            loaded = onnx_asr.load_vad(
                vad,
                providers=["CPUExecutionProvider"],
                path=str(path),
                sess_options=_session_options(1),
            )
        except Exception as exc:
            msg = f"Не удалось загрузить детектор речи {vad}: {exc}"
            raise EngineError(msg) from exc
        self._vads[vad] = loaded
        return loaded

    def iter_segments(
        self, waveform: np.ndarray, *, sample_rate: int = 16000, vad: str | None = None
    ) -> Iterator[Segment]:
        """Распознать волну и вернуть итератор сегментов (ленивый)."""
        if not self._loaded_event.is_set():
            self.warm_up()
        self.used = time.monotonic()
        if self._settings.memory_mib:
            import psutil

            if psutil.Process().memory_info().rss > self._settings.memory_mib * 1024**2:
                raise EngineError("Достигнут порог памяти --memory-mib")
        vad_id = vad if vad is not None else self._settings.vad
        model = self._get_asr(self._settings.model, self._settings.precision)
        try:
            if self._settings.model.startswith("tinyasr-"):
                if vad_id != "silero-vad":
                    raise EngineError("TinyASR использует Silero VAD")
                yield from model.segments(waveform, sample_rate)
                return
            vad_instance = self._get_vad(vad_id)
            if hasattr(model, "with_timestamps"):
                model = model.with_timestamps()
            pipeline = model.with_vad(
                vad_instance,
                min_silence_duration_ms=self._settings.vad_min_silence_ms,
            )
            results = pipeline.recognize(waveform, sample_rate=sample_rate)
            for res in results:
                yield Segment(res.start, res.end, res.text, words=_timed_words(res))
        except EngineError:
            raise
        except Exception as exc:
            msg = f"Ошибка распознавания: {exc}"
            raise EngineError(msg) from exc
