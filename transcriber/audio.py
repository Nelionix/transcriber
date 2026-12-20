"""Decode bounded audio, providing seekable input for MOV-family containers."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import pathlib
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from typing import BinaryIO

import numpy as np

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


@contextlib.contextmanager
def _source(source: bytes) -> Iterator[tuple[str, tuple[int, ...]]]:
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
                directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="transcriber-"))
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


def _read_pcm(
    cmd: list[str],
    fds: tuple[int, ...],
    stdin_data: bytes | None,
    limit: int,
    cancel: threading.Event | None,
) -> bytes:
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

        def watch() -> None:
            for _ in range(_TIMEOUT_S * 5):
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
            pcm = io.BytesIO()
            while chunk := proc.stdout.read(256 * 1024):
                if cancel and cancel.is_set():
                    raise AudioDecodeError("Обработка отменена")
                if pcm.tell() + len(chunk) > limit:
                    raise AudioDecodeError(
                        "Запись слишком длинная для лимита памяти. Разделите ее на части."
                    )
                pcm.write(chunk)
            code = proc.wait()
            if expired.is_set():
                raise AudioDecodeError("Декодирование прервано")
            if code or not pcm.tell():
                errors.join()
                logger.warning(
                    "FFmpeg завершил декодирование с кодом %d, получено %d байт PCM. %r",
                    code,
                    pcm.tell(),
                    diagnostic.decode("utf-8", "replace").strip(),
                )
                raise AudioDecodeError("Не удалось прочитать аудиофайл. Проверьте формат записи.")
            return pcm.getvalue()
        finally:
            finished.set()
            if proc.poll() is None:
                proc.kill()
            errors.join()


def decode_channels(
    source: bytes,
    *,
    hint: str | None = None,
    limit: int = DEFAULT_PCM_LIMIT,
    cancel: threading.Event | None = None,
) -> np.ndarray:
    """Decode 16 kHz float32. Only a genuine stereo source can use channel mode."""
    if cancel and cancel.is_set():
        raise AudioDecodeError("Обработка отменена")
    try:
        with _source(source) as (name, fds):
            stdin_data = source if name == "pipe:0" else None
            options = [
                "-v",
                "error",
                "-protocol_whitelist",
                "pipe" if stdin_data is not None else "file",
                "-format_whitelist",
                _FORMATS,
            ]
            if hint:
                options.extend(["-f", hint])
            probe = subprocess.run(
                [
                    "ffprobe",
                    *options,
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=channels",
                    "-of",
                    "csv=p=0",
                    name,
                ],
                input=stdin_data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=30,
                pass_fds=fds,
                check=False,
            )
            if probe.returncode:
                logger.warning("ffprobe не смог прочитать контейнер, код %d", probe.returncode)
                raise AudioDecodeError("Не удалось прочитать аудиофайл. Проверьте формат записи.")
            if not probe.stdout.strip():
                raise AudioDecodeError("Не удалось прочитать аудиофайл. Нет звуковой дорожки.")
            channels = 2 if probe.stdout.splitlines()[0].split(b",")[0] == b"2" else 1
            cmd = [
                "ffmpeg",
                "-nostdin",
                "-xerror",
                *options,
                "-i",
                name,
                "-map",
                "0:a:0",
                "-ac",
                str(channels),
                "-ar",
                "16000",
                "-f",
                "f32le",
                "pipe:1",
            ]
            pcm = _read_pcm(cmd, fds, stdin_data, limit, cancel)
    except FileNotFoundError as exc:
        raise AudioDecodeError("Установите FFmpeg и ffprobe и повторите.") from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioDecodeError("Превышено время проверки записи") from exc
    return np.frombuffer(pcm, dtype="<f4").reshape(-1, channels)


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
