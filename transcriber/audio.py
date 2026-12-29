"""Decode bounded audio, providing seekable input for MOV-family containers."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import logging
import math
import os
import pathlib
import subprocess
import threading
import wave
from collections.abc import Generator, Iterator
from typing import BinaryIO

import numpy as np

from .privacy import temporary
from .sound import Levels, Sound

logger = logging.getLogger("transcriber.audio")
_TIMEOUT_S = 600
DEFAULT_PCM_LIMIT = 512 * 1024**2
# Accept self-contained media containers. Exclude playlists and image sequences.
_FORMATS = (
    "wav,ogg,mp3,flac,aac,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,asf,avi,"
    "aiff,amr,ape,au,caf,flv,mpc,mpc8,mpeg,mpegts,ac3,eac3,wv,w64"
)


class AudioDecodeError(ValueError):
    """Readable audio input error."""


Media = bytes | pathlib.Path


def size(source: Media) -> int:
    return len(source) if isinstance(source, bytes) else source.stat().st_size


@contextlib.contextmanager
def _source(source: Media) -> Iterator[tuple[str, tuple[int, ...]]]:
    if isinstance(source, pathlib.Path):
        yield str(source.resolve()), ()
        return
    # The MOV demuxer may need to seek backwards from a trailing moov atom.
    if hasattr(os, "memfd_create") and pathlib.Path("/proc/self/fd").is_dir():
        fd = os.memfd_create("audio", os.MFD_CLOEXEC)
        try:
            with os.fdopen(fd, "wb", closefd=False) as handle:
                handle.write(source)
            os.lseek(fd, 0, os.SEEK_SET)
            yield f"/proc/self/fd/{fd}", (fd,)
        finally:
            os.close(fd)
    elif source[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"):
        # Windows has no memfd. Both tools must be able to reopen the same
        # closed file and seek through it, regardless of the upload filename.
        with contextlib.ExitStack() as stack:
            try:
                directory = stack.enter_context(temporary())
                path = pathlib.Path(directory, "media")
                path.write_bytes(source)
            except OSError as exc:
                raise AudioDecodeError(
                    "Не удалось создать временную копию записи. "
                    "Проверьте свободное место и доступ к папке временных файлов."
                ) from exc
            yield str(path), ()
    else:
        yield "pipe:0", ()


def _feed(process: subprocess.Popen[bytes], data: bytes) -> None:
    assert process.stdin is not None
    with contextlib.suppress(BrokenPipeError), process.stdin:
        process.stdin.write(data)


def _drain_errors(stream: BinaryIO, diagnostic: bytearray) -> None:
    # Drain concurrently with PCM, keeping only a bounded prefix for the server log.
    while chunk := stream.read(8192):
        diagnostic.extend(chunk[: 1024 - len(diagnostic)])


def _blocks(
    cmd: list[str],
    fds: tuple[int, ...],
    stdin_data: bytes | None,
    block_bytes: int,
    limit: int,
    cancel: threading.Event | None,
) -> Iterator[bytes]:
    # Bound output even if a container has no trustworthy duration metadata.
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=fds,
    ) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        diagnostic = bytearray()
        errors = threading.Thread(target=_drain_errors, args=(proc.stderr, diagnostic), daemon=True)
        expired = threading.Event()
        finished = threading.Event()

        waiting = threading.Event()

        def watch() -> None:
            ticks = 0
            while ticks < _TIMEOUT_S * 5:
                ticks = ticks + 1 if waiting.is_set() else 0
                if finished.wait(0.2):
                    return
                if cancel and cancel.is_set():
                    break
            expired.set()
            proc.kill()

        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()
        errors.start()
        if stdin_data is not None:
            threading.Thread(target=_feed, args=(proc, stdin_data), daemon=True).start()
        try:
            total = 0
            waiting.set()
            while chunk := proc.stdout.read(block_bytes):
                waiting.clear()
                if cancel and cancel.is_set():
                    raise AudioDecodeError("Обработка отменена")
                total += len(chunk)
                if total > limit:
                    raise AudioDecodeError(
                        "Запись слишком длинная для лимита памяти. Разделите ее на части."
                    )
                yield chunk
                waiting.set()
            code = proc.wait()
            if expired.is_set():
                raise AudioDecodeError("Декодирование прервано")
            if code or not total:
                errors.join()
                logger.warning(
                    "FFmpeg завершил декодирование с кодом %d, получено %d байт PCM", code, total
                )
                raise AudioDecodeError("Не удалось прочитать аудиофайл. Проверьте формат записи.")
        finally:
            finished.set()
            if proc.poll() is None:
                proc.kill()
            errors.join()


def _options(pipe: bool, hint: str | None = None) -> list[str]:
    options = [
        "-v",
        "error",
        "-protocol_whitelist",
        "pipe" if pipe else "file",
        "-format_whitelist",
        _FORMATS,
    ]
    if hint:
        options.extend(["-f", hint])
    return options


def _probe(name: str, fds: tuple[int, ...], data: bytes | None, options: list[str]) -> dict:
    probe = subprocess.run(
        [
            "ffprobe",
            *options,
            "-select_streams",
            "a",
            "-show_entries",
            "format=duration:stream=index,channels,sample_rate,codec_name,duration:stream_tags=language",
            "-of",
            "json",
            name,
        ],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=30,
        pass_fds=fds,
        check=False,
    )
    if probe.returncode:
        logger.warning("ffprobe не смог прочитать контейнер, код %d", probe.returncode)
        raise AudioDecodeError("Не удалось прочитать аудиофайл. Проверьте формат записи.")
    meta: dict = json.loads(probe.stdout)
    if not meta.get("streams"):
        raise AudioDecodeError("Не удалось прочитать аудиофайл. Нет звуковой дорожки.")
    return meta


def stream(
    source: Media,
    *,
    seconds: int,
    limit: int,
    cancel: threading.Event | None = None,
    hint: str | None = None,
    sound: Sound | None = None,
    preview: bool = False,
    metadata: dict | None = None,
    reduction_db: int | None = None,
) -> Generator[tuple[np.ndarray, float], None, None]:
    """Bound total PCM even for bad metadata. Only auto mode needs an extra sample."""
    sound = sound or Sound()
    if sound.profile == "auto" or sound.channel == "auto":
        analysis, _ = _analyze(source, sound, True, cancel)
        sound, reduction_db = _resolve(sound, analysis)
    profile = sound.profile
    if cancel and cancel.is_set():
        raise AudioDecodeError("Обработка отменена")
    try:
        with _source(source) as (name, fds):
            data = source if name == "pipe:0" and isinstance(source, bytes) else None
            options = _options(data is not None, hint)
            info = _probe(name, fds, data, options)
            if sound.track > len(info["streams"]):
                raise AudioDecodeError(
                    f"Дорожка {sound.track} отсутствует. Всего дорожек — {len(info['streams'])}."
                )
            track = info["streams"][sound.track - 1]
            if metadata is not None:
                metadata.update(info)
            inputs = int(track.get("channels") or 1)
            channels = 2 if inputs == 2 and sound.channel == "both" else 1
            effects = []
            if sound.channel == "separate":
                if not 1 <= inputs <= 8:
                    raise AudioDecodeError("Раздельно поддерживается до 8 каналов")
                channels = inputs
            if sound.channel in ("left", "right"):
                index = int(sound.channel == "right")
                if index >= inputs:
                    raise AudioDecodeError("Нет правого канала. Выберите моно или левый канал.")
                effects.append(f"pan=mono|c0=c{index}")
            elif sound.channel == "mix":
                effects.append("aformat=channel_layouts=mono")
            filters = sound.filters(profile, reduction_db)
            if filters:
                effects.extend(
                    ["aresample=16000", *filters.values(), "alimiter=limit=0.96:level=0:latency=1"]
                )
            duration = float(track.get("duration") or info.get("format", {}).get("duration") or 0)
            if not math.isfinite(duration) or duration < 0:
                duration = 0
            frame = channels * 4
            rate = 16000 * frame
            block = min(seconds * rate, limit // frame * frame)
            if block < 1 or (seconds and block < rate):
                raise AudioDecodeError("Лимит PCM меньше одной секунды звука")
            cmd = [
                "ffmpeg",
                "-nostdin",
                "-xerror",
                *options,
                "-threads",
                "1",
                "-i",
                name,
                "-map",
                f"0:a:{sound.track - 1}",
                *(["-t", "15"] if preview else []),
                *(["-filter_threads", "1", "-af", ",".join(effects)] if effects else []),
                *([] if sound.channel == "separate" else ["-ac", str(channels)]),
                "-ar",
                "16000",
                "-f",
                "f32le",
                "pipe:1",
            ]
            maximum = 24 * 3600 * rate
            for raw in _blocks(cmd, fds, data, block, maximum, cancel):
                yield np.frombuffer(raw, dtype="<f4").reshape(-1, channels), duration
    except FileNotFoundError as exc:
        raise AudioDecodeError("Установите FFmpeg и ffprobe и повторите.") from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioDecodeError("Превышено время проверки записи") from exc


def _analyze(
    source: Media, sound: Sound, full: bool, cancel: threading.Event | None = None
) -> tuple[dict, np.ndarray]:
    full = full or sound.channel == "auto" or sound.profile == "auto"
    original = Sound(track=sound.track, channel="both" if sound.channel == "auto" else sound.channel)
    levels = None
    info: dict = {}
    first = None
    length = 0
    for samples, _ in stream(
        source,
        seconds=15,
        limit=1920000,
        sound=original,
        preview=not full,
        metadata=info,
        cancel=cancel,
    ):
        if levels is None:
            levels = Levels(samples.shape[1])
            first = samples
        levels.add(samples)
        length += len(samples)
    if first is None or levels is None:
        raise AudioDecodeError("Нет звука для анализа")
    tracks = info["streams"][:128]
    rate = int(tracks[sound.track - 1].get("sample_rate") or 0)
    stats = levels.result(rate, sound.channel == "auto")
    stats.update(tracks=tracks, checked_s=round(length / 16000, 3), full=full)
    return stats, first


def _resolve(sound: Sound, stats: dict) -> tuple[Sound, int | None]:
    automatic = sound.profile == "auto"
    profile = stats["suggested"] if automatic else sound.profile
    channel = stats["suggested_channel"] if sound.channel == "auto" else sound.channel
    reduction = stats["reduction_db"] if automatic else None
    return sound.model_copy(update={"profile": profile, "channel": channel}), reduction


def _wav(data: np.ndarray) -> str:
    if data.shape[1] > 2:
        data = data.mean(axis=1, keepdims=True)
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(data.shape[1])
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes((np.clip(data, -1, 1) * 32767).astype("<i2").tobytes())
    return base64.b64encode(out.getvalue()).decode("ascii")


def diagnose(source: Media, sound: Sound, full: bool, listen: bool = False) -> dict:
    try:
        stats, first = _analyze(source, sound, full)
    except AudioDecodeError as exc:
        if "Проверьте формат" in str(exc):
            raise AudioDecodeError(
                "Не удалось декодировать запись. Контейнер или дорожка повреждены "
                "либо кодек не поддерживается. Проверьте копию оригинала и версию FFmpeg."
            ) from exc
        raise
    resolved, reduction = _resolve(sound, stats)
    filters = resolved.filters(resolved.profile, reduction)
    stats.update(profile=resolved.profile, channel=resolved.channel, effects=list(filters),
                 reduction_db=(reduction or 10) if "noise" in filters else 0)
    if listen:
        after = np.concatenate(
            [s for s, _ in stream(source, seconds=15, limit=1920000, sound=resolved, preview=True, reduction_db=reduction)]
        )
        stats.update(before=_wav(first), after=_wav(after))
    return stats


def decode_channels(
    source: Media,
    *,
    hint: str | None = None,
    limit: int = DEFAULT_PCM_LIMIT,
    cancel: threading.Event | None = None,
) -> np.ndarray:
    parts = []
    total = 0
    for samples, _ in stream(
        source, seconds=15, limit=max(limit, 128000), hint=hint, cancel=cancel
    ):
        total += samples.nbytes
        if total > limit:
            raise AudioDecodeError(
                "Запись слишком длинная для лимита памяти. Разделите ее на части."
            )
        parts.append(samples)
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def decode(source: bytes, *, hint: str | None = None) -> np.ndarray:
    """Декодировать аудиобайты в float32-волну: моно, 16 кГц.

    Стереозаписи сводятся в моно усреднением каналов.
    """
    channels = decode_channels(source, hint=hint)
    if channels.ndim == 2 and channels.shape[1] > 1:
        return channels.mean(axis=1)
    return channels.reshape(-1)


def channel_energy(
    stereo: np.ndarray, start: float, end: float, sample_rate: int = 16000
) -> np.ndarray:
    """Энергия RMS каждого канала на интервале [start, end) в секундах."""
    from_idx = max(0, int(start * sample_rate))
    to_idx = max(from_idx + 1, int(end * sample_rate))
    chunk = stereo[from_idx:to_idx]
    if chunk.size == 0:
        return np.zeros(stereo.shape[1], dtype=np.float64)
    return np.sqrt((chunk.astype(np.float64) ** 2).mean(axis=0))


def is_channel_split(stereo: np.ndarray, sample_rate: int = 16000) -> bool:
    """Определить «телефонную» стереозапись: говорящие в разных каналах.

    Вычисляется огибающая RMS кадрами 30 мс с порогом
    2 % от максимума канала; корреляция сырых каналов меньше 0,1 и доля
    пересечения активных кадров меньше 0,2. Дублированное моно дает корреляцию
    и пересечение около 1 — остается моно; настоящий стереозвонок — (0, 0).
    """
    if stereo.ndim != 2 or stereo.shape[1] != 2:
        return False
    frame = max(1, int(sample_rate * 0.03))
    n_frames = len(stereo) // frame
    if n_frames == 0:
        return False
    frames = stereo[: n_frames * frame].reshape(n_frames, frame, 2)
    rms = np.empty((n_frames, 2), dtype=np.float64)
    sums = np.zeros(2)
    cross = np.zeros((2, 2))
    for start in range(0, n_frames, 1024):
        block = frames[start : start + 1024].astype(np.float64)
        rms[start : start + len(block)] = np.sqrt((block**2).mean(axis=1))
        flat = block.reshape(-1, 2)
        sums += flat.sum(axis=0)
        cross += flat.T @ flat
    peak = rms.max(axis=0)
    if min(peak[0], peak[1]) < max(1e-5, 0.01 * max(peak[0], peak[1])):
        return False
    active = (rms > 0.02 * peak).T
    if not active.any(axis=1).all():
        return False
    cov = cross - np.outer(sums, sums) / (n_frames * frame)
    denom = float(np.sqrt(max(0, cov[0, 0] * cov[1, 1])))
    if denom == 0:
        return False
    correlation = abs(float(cov[0, 1] / denom))
    both = active[0] & active[1]
    union = active[0] | active[1]
    overlap = float(both.sum()) / float(union.sum()) if union.sum() else 1.0
    return correlation < 0.1 and overlap < 0.2


def duration_s(waveform: np.ndarray, sample_rate: int = 16000) -> float:
    """Длительность волны в секундах."""
    return len(waveform) / sample_rate


def speech_blocks(blocks: Iterator[tuple[np.ndarray, float]]) -> Iterator[tuple[np.ndarray, float]]:
    """Move cuts to a quiet 80 ms interval near the edge without losing samples."""
    tail = None
    duration = 0.0
    received = 0
    for samples, duration in blocks:
        received += len(samples)
        if tail is not None:
            samples = np.concatenate((tail, samples))
            tail = None
        frames = min(20, len(samples) // (1280 * 4))
        if frames > 1 and duration > received / 16000 + 0.5:
            edge = samples[-frames * 1280 :].reshape(frames, -1)
            energy = (edge * edge).mean(axis=1)
            quiet = int(np.argmin(energy))
            if energy[quiet] < 0.0004 and energy[quiet] < energy.mean() * 0.5:
                cut = (frames - quiet) * 1280 - 640
                tail = samples[-cut:].copy()
                samples = samples[:-cut]
        yield samples, duration
    if tail is not None:
        yield tail, duration
