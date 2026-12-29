"""Разделение говорящих: модели sherpa-onnx и назначение меток.

Модуль скачивает и кеширует веса (сегментация pyannote 3.0 и эмбеддинги
CAM++), выполняет разделение говорящих и раздает номера говорящих отрезкам
распознавания.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import os
import pathlib
import shutil
import tarfile
import tempfile
import threading
import urllib.request
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from functools import lru_cache
from itertools import accumulate
from typing import Any

import numpy as np

from .catalog import downloads_disabled
from .config import Settings
from .paragraphs import Segment, Word, word_text

logger = logging.getLogger("transcriber")

# Контрольные суммы весов из релизов sherpa-onnx.
_SEGMENTATION_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
)
_SEGMENTATION_MEMBER = "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
_SEGMENTATION_SHA256 = "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"
_EMBEDDING_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)
# Метка пишется латиницей как есть (пользовательский агент для скачивания весов).
_USER_AGENT = "transcriber-local/1.2"
_EMBEDDING_SHA256 = "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"


class DiarizationError(RuntimeError):
    """Ошибка разделения говорящих (сообщения — по-русски, для пользователя)."""


@dataclasses.dataclass(frozen=True, slots=True)
class SpeakerTurn:
    """Реплика одного говорящего: границы в секундах, номер с 1."""

    start: float
    end: float
    speaker: int


def overlap_intervals(turns: Iterable[SpeakerTurn | Segment]) -> list[tuple[float, float]]:
    """Union of spans with at least two distinct active speakers (200 ms minimum)."""
    events = []
    for turn in turns:
        if turn.speaker and turn.end > turn.start:
            events.append((turn.start, turn.speaker, 1))
            events.append((turn.end, turn.speaker, -1))
    active: dict[int, int] = {}
    spans: list[tuple[float, float]] = []
    previous = 0.0
    for instant, speaker, delta in sorted(events):
        if instant > previous and len(active) >= 2:
            if spans and spans[-1][1] == previous:
                spans[-1] = spans[-1][0], instant
            else:
                spans.append((previous, instant))
        active[speaker] = active.get(speaker, 0) + delta
        if not active[speaker]:
            del active[speaker]
        previous = instant
    return [(a, b) for a, b in spans if b - a >= 0.2 - 1e-9]


@dataclasses.dataclass(frozen=True, slots=True)
class Diarization:
    """Результат разделения говорящих; source — «model» или «channels»."""

    turns: tuple[SpeakerTurn, ...]
    num_speakers: int
    source: str


def _sha256_of(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_to(url: str, target: pathlib.Path) -> None:
    """Download only to a private staging directory."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, target.open("xb") as handle:
            while chunk := response.read(1024 * 1024):
                if handle.tell() + len(chunk) > 64 * 1024**2:
                    raise ValueError("Слишком большой файл модели")
                handle.write(chunk)
    except Exception as exc:
        raise DiarizationError(f"Не удалось скачать модель разделения говорящих: {exc}") from exc


def _verify_hash(path: pathlib.Path, expected: str, name: str) -> None:
    actual = _sha256_of(path)
    if actual != expected:
        path.unlink(missing_ok=True)
        msg = (
            f"Проверка целостности модели не пройдена ({name}): "
            f"ожидался SHA-256 {expected}, получен {actual}"
        )
        raise DiarizationError(msg)


@lru_cache(maxsize=16)
def _catalog_digest(path: pathlib.Path, fingerprint: tuple[int, ...]) -> str:
    # Health polls share this result. Activation always reads the file again.
    return _sha256_of(path)


def model_status(settings: Settings) -> dict[str, object]:
    missing: list[str] = []
    damaged: list[str] = []
    for name, digest in (("segmentation.onnx", _SEGMENTATION_SHA256),
                         ("embedding.onnx", _EMBEDDING_SHA256)):
        path = settings.diarization_dir / name
        try:
            st = path.stat()
            key = (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns)
            if not path.is_file() or _catalog_digest(path, key) != digest:
                damaged.append(name)
        except FileNotFoundError:
            missing.append(name)
        except OSError:
            damaged.append(name)
    return {"installed": not (missing or damaged), "missing": missing, "damaged": damaged}


def ensure_models(settings: Settings) -> tuple[pathlib.Path, pathlib.Path]:
    """Вернуть пути к весам, при необходимости скачать и проверить их.

    Сегментация приходит архивом: из него извлекается model.onnx и
    проверяется хеш исходного файла. Официальный релиз CAM++ уже содержит
    нужные метки sherpa-onnx — правка метаданных не требуется.
    """
    directory = pathlib.Path(settings.diarization_dir)
    seg_path = directory / "segmentation.onnx"
    emb_path = directory / "embedding.onnx"
    seg_ok = seg_path.is_file() and _sha256_of(seg_path) == _SEGMENTATION_SHA256
    emb_ok = emb_path.is_file() and _sha256_of(emb_path) == _EMBEDDING_SHA256
    if seg_ok and emb_ok:
        return seg_path, emb_path
    if settings.offline or settings.private or downloads_disabled():
        invalid = [p.name for p, ok in ((seg_path, seg_ok), (emb_path, emb_ok)) if not ok]
        raise DiarizationError("Отсутствуют или повреждены файлы разделения голосов: " + ", ".join(invalid))
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        msg = f"Не удалось создать папку моделей разделения говорящих: {exc}"
        raise DiarizationError(msg) from exc
    with tempfile.TemporaryDirectory(dir=directory, prefix=".download-") as tmp:
        if not seg_ok:
            archive = pathlib.Path(tmp) / "segmentation.tar.bz2"
            staged = pathlib.Path(tmp) / seg_path.name
            _download_to(_SEGMENTATION_URL, archive)
            try:
                with tarfile.open(archive, "r:bz2") as tar:
                    info = tar.getmember(_SEGMENTATION_MEMBER)
                    if not info.isfile() or info.size > 64 * 1024**2:
                        raise ValueError("Неверный файл сегментации")
                    member = tar.extractfile(info)
                    if member is None:
                        raise ValueError("Нет модели сегментации")
                    with member, staged.open("xb") as out:
                        shutil.copyfileobj(member, out)
            except Exception as exc:
                raise DiarizationError(f"Не удалось распаковать модель сегментации: {exc}") from exc
            _verify_hash(staged, _SEGMENTATION_SHA256, "сегментация")
            os.replace(staged, seg_path)
        if not emb_ok:
            staged = pathlib.Path(tmp) / emb_path.name
            _download_to(_EMBEDDING_URL, staged)
            _verify_hash(staged, _EMBEDDING_SHA256, "эмбеддинги")
            os.replace(staged, emb_path)
    return seg_path, emb_path


_DIARIZER_CACHE: dict[tuple[str, int | None], Any] = {}
_CACHE_LOCK = threading.Lock()


@dataclasses.dataclass(slots=True)
class _LoadedDiarizer:
    """Разделитель говорящих и его конфигурация (изменяемая перед прогоном)."""

    impl: Any
    config: Any


def load_diarizer(settings: Settings) -> _LoadedDiarizer:
    """Загрузить (и закешировать) разделитель говорящих sherpa-onnx."""
    seg_path, emb_path = ensure_models(dataclasses.replace(settings, offline=True))
    key = (str(seg_path.parent), settings.threads)
    with _CACHE_LOCK:
        cached: _LoadedDiarizer | None = _DIARIZER_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        import sherpa_onnx

        threads = settings.threads if settings.threads is not None else 4
        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(seg_path)
                )
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                str(emb_path), num_threads=threads
            ),
            clustering=sherpa_onnx.FastClusteringConfig(
                num_clusters=-1, threshold=settings.diarization_threshold
            ),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        diarizer = _LoadedDiarizer(
            impl=sherpa_onnx.OfflineSpeakerDiarization(config), config=config
        )
    except Exception as exc:
        msg = f"Не удалось загрузить модели разделения говорящих: {exc}"
        raise DiarizationError(msg) from exc
    with _CACHE_LOCK:
        _DIARIZER_CACHE[key] = diarizer
    return diarizer


def run_diarization(
    diarizer: Any, waveform: np.ndarray, *, num_speakers: int | None, threshold: float
) -> Diarization:
    """Выполнить разделение говорящих над волной 16 кГц float32.

    num_speakers=None — число говорящих определяется автоматически
    с заданным порогом кластеризации threshold.
    """
    # Число говорящих и порог задаются перед каждым прогоном: конфигурация
    # передается в реализацию через set_config (объект C++ без полей Python).
    clustering = diarizer.config.clustering
    clustering.num_clusters = num_speakers if num_speakers else -1
    clustering.threshold = threshold
    diarizer.impl.set_config(diarizer.config)
    try:
        # Give the final embedding window trailing silence. Never report padding as speech.
        padded = np.pad(np.asarray(waveform, dtype=np.float32), (0, 2 * 16000))
        result = diarizer.impl.process(padded)
    except Exception as exc:
        msg = f"Ошибка разделения говорящих: {exc}"
        raise DiarizationError(msg) from exc
    duration = len(waveform) / 16000
    ids: dict[int, int] = {}
    turns = tuple(
        SpeakerTurn(
            max(0.0, seg.start), min(seg.end, duration), ids.setdefault(seg.speaker, len(ids) + 1)
        )
        for seg in result.sort_by_start_time()
        if min(seg.end, duration) > max(0.0, seg.start)
    )
    return Diarization(turns=turns, num_speakers=len(ids), source="model")


class _Timeline:
    def __init__(self, turns: tuple[SpeakerTurn, ...]):
        self.turns = sorted(turns, key=lambda turn: turn.start)
        self.starts = [turn.start for turn in self.turns]
        self.by_end = sorted(self.turns, key=lambda turn: turn.end)
        self.end_times = [turn.end for turn in self.by_end]
        self.ends = list(accumulate((turn.end for turn in self.turns), max))

    def speaker(self, span: Segment | Word) -> int | None:
        lo = bisect_right(self.ends, span.start)
        hi = bisect_left(self.starts, span.end)
        weights: dict[int, float] = {}
        for turn in self.turns[lo:hi]:
            overlap = min(turn.end, span.end) - max(turn.start, span.start)
            if overlap > 0:
                weights[turn.speaker] = weights.get(turn.speaker, 0) + overlap
        if not weights:
            # Search both sides of a gap. Prefer the earlier turn on equal distances.
            left = bisect_right(self.end_times, span.start)
            candidates = self.by_end[max(0, left - 1) : left] + self.turns[hi : hi + 1]
            nearest = min(
                candidates or self.turns,
                key=lambda t: max(t.start - span.end, span.start - t.end, 0),
            )
            return nearest.speaker
        if len(weights) > 1:
            if isinstance(span, Segment):
                return None  # No word timings, do not invent a speaker change.
            if max(weights.values()) <= 0.6 * sum(weights.values()):
                return None
        return max(weights, key=lambda k: weights[k])


def assign_speakers(segments: list[Segment], diarization: Diarization) -> list[Segment]:
    """Keep every word exactly once. Split at actual word boundaries."""
    if not diarization.turns:
        return list(segments)
    timeline = _Timeline(diarization.turns)
    result: list[Segment] = []
    for seg in segments:
        if not seg.words:
            result.append(dataclasses.replace(seg, speaker=timeline.speaker(seg)))
            continue
        first = 0
        start = seg.start
        speaker = timeline.speaker(seg.words[0])
        for i in range(1, len(seg.words) + 1):
            last = i == len(seg.words)
            next_speaker = None if last else timeline.speaker(seg.words[i])
            if not last and next_speaker == speaker:
                continue
            stop = seg.end if last else seg.words[i].start
            group = seg.words[first:i]
            result.append(Segment(start, stop, word_text(group), speaker, group))
            start, first, speaker = stop, i, next_speaker
    return result


def assign_speakers_by_channels(
    segments: list[Segment], stereo_waveform: np.ndarray, sample_rate: int = 16000
) -> list[Segment]:
    """Назначить говорящих по каналам стереозаписи (1 + номер канала)."""
    from .audio import channel_energy

    result: list[Segment] = []
    for seg in segments:
        energies = channel_energy(stereo_waveform, seg.start, seg.end, sample_rate)
        speaker = int(np.argmax(energies)) + 1
        result.append(Segment(start=seg.start, end=seg.end, text=seg.text, speaker=speaker))
    return result


def speaker_shares(segments: list[Segment], num_speakers: int) -> dict[int, float]:
    """Доля времени речи каждого говорящего в процентах (целые)."""
    total = sum(max(0.0, seg.end - seg.start) for seg in segments)
    if total <= 0:
        return {speaker: 0.0 for speaker in range(1, num_speakers + 1)}
    if num_speakers == 1:
        return {1: 100.0}
    per_speaker = {speaker: 0.0 for speaker in range(1, num_speakers + 1)}
    for seg in segments:
        if seg.speaker is not None and seg.speaker in per_speaker:
            per_speaker[seg.speaker] += max(0.0, seg.end - seg.start)
    return {speaker: round(100.0 * value / total) for speaker, value in per_speaker.items()}


class Voices:
    """Match distinct local labels one-to-one within one recording only."""

    def __init__(self, settings: Settings, requested: int | None):
        self.path = pathlib.Path(settings.diarization_dir) / "embedding.onnx"
        self.limit = requested or settings.max_speakers
        self.extractor: Any = None
        self.profiles: dict[int, np.ndarray] = {}
        self.count = 0

    def match(self, samples: np.ndarray, segments: list[Segment]) -> list[Segment]:
        if not self.path.is_file() or not segments:
            return segments
        vectors: dict[int, np.ndarray] = {}
        labels = sorted({seg.speaker for seg in segments if seg.speaker})
        try:
            if self.extractor is None:
                import sherpa_onnx

                self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
                    sherpa_onnx.SpeakerEmbeddingExtractorConfig(str(self.path), num_threads=1)
                )
            for label in labels:
                seg = max(
                    (s for s in segments if s.speaker == label), key=lambda s: s.end - s.start
                )
                start = max(0, int(seg.start * 16000))
                clip = samples[start : min(start + 128000, int(seg.end * 16000))]
                if len(clip) < 8000:
                    continue
                stream = self.extractor.create_stream()
                stream.accept_waveform(16000, clip.mean(axis=1, dtype=np.float32))
                stream.input_finished()
                if self.extractor.is_ready(stream):
                    vector = np.asarray(self.extractor.compute(stream))
                    vectors[label] = vector / max(1e-8, float(np.linalg.norm(vector)))
        except Exception:
            logger.warning("Не удалось сопоставить голоса между блоками")
            return segments
        candidates = sorted(
            ((float(v @ p), i, j) for i, v in vectors.items() for j, p in self.profiles.items()),
            reverse=True,
        )
        mapping: dict[int, int] = {}
        for score, i, j in candidates:
            if score >= 0.42 and i not in mapping and j not in mapping.values():
                mapping[i] = j
        for label in labels:
            if label in mapping:
                continue
            available = [j for j in range(1, self.limit + 1) if j not in mapping.values()]
            if not available:
                return segments
            fresh = next((j for j in available if j not in self.profiles), None)
            best = next(
                (j for _, i, j in candidates if i == label and j in available), available[0]
            )
            mapping[label] = (
                (fresh or best)
                if label in vectors
                else (label if label in available else available[0])
            )
        for i, v in vectors.items():
            idx = mapping[i]
            avg = self.profiles.get(idx, v) * 2 + v
            self.profiles[idx] = avg / max(1e-8, float(np.linalg.norm(avg)))
        self.count = max([self.count, *mapping.values()])
        return [
            dataclasses.replace(seg, speaker=mapping.get(seg.speaker, seg.speaker))
            if seg.speaker
            else seg
            for seg in segments
        ]


def clear_cache() -> None:
    with _CACHE_LOCK:
        _DIARIZER_CACHE.clear()
