"""Разделение говорящих в отдельном рабочем процессе.

Рабочий процесс держит загруженные модели sherpa-onnx и выполняет
разделение говорящих, пока основной процесс распознает речь: так
нативные вычисления не конкурируют за GIL с потоком распознавания и
не блокируют цикл событий сервера. Волна передается через
multiprocessing.shared_memory.SharedMemory (только в ОЗУ, на диск не
пишется), результат возвращается как список реплик по каналу Pipe.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import logging
import multiprocessing
import os
import secrets
import threading
import time
from collections.abc import Callable
from multiprocessing import shared_memory
from typing import Any

import numpy as np

from .config import Settings
from .diarize import Diarization, SpeakerTurn, load_diarizer, run_diarization

logger = logging.getLogger("transcriber")


class WorkerUnavailable(RuntimeError):
    """Рабочий процесс недоступен или не ответил в срок."""


def _worker_main(settings_kwargs: dict, fn: Callable[..., Any], conn) -> None:  # type: ignore[no-untyped-def]
    """Точка входа рабочего процесса: загрузить модели и служить запросы.

    При fn=None разделитель загружается из настроек. Для каждого запроса
    процесс возвращает идентификатор и результат либо сообщение об ошибке.
    """
    try:
        settings = Settings(**settings_kwargs)
        if fn is None:
            loaded = load_diarizer(settings)

            def executor(wave, *, num_speakers=None, threshold=0.0) -> Any:
                return run_diarization(loaded, wave, num_speakers=num_speakers, threshold=threshold)
        else:
            executor = fn
        conn.send(("ready", None))
    except Exception as exc:
        conn.send(("err", repr(exc)))
        return
    while True:
        try:
            message = conn.recv()
        except (EOFError, KeyboardInterrupt):
            return
        if message[0] == "close":
            return
        _, request_id, name, shape, num_speakers, threshold = message
        try:
            shm = shared_memory.SharedMemory(name=name)
            try:
                wave = np.ndarray(shape, dtype=np.float32, buffer=shm.buf)
                result = executor(wave, num_speakers=num_speakers, threshold=threshold)
                payload = (
                    [(t.start, t.end, t.speaker) for t in result.turns],
                    result.num_speakers,
                )
                conn.send(("ok", request_id, payload))
            finally:
                shm.close()
        except Exception as exc:
            conn.send(("err", request_id, repr(exc)))


class DiarizeProcessWorker:
    """Ленивый постоянный рабочий процесс разделения говорящих.

    Создается при первом обращении через forkserver или spawn,
    переживает несколько заданий, при смерти перезапускается. Волна
    передается через общую память в ОЗУ, результат — по каналу.
    """

    def __init__(self, settings: Settings, fn: Callable[..., Any] | None = None) -> None:
        self._settings_kwargs = dataclasses.asdict(settings)
        self._fn = fn
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._ctx: Any = None
        self._proc: Any = None
        self._conn: Any = None

    def _receive(self, timeout_s: float, cancel: threading.Event | None) -> Any:
        deadline = time.monotonic() + timeout_s
        while not self._closed.is_set() and not (cancel and cancel.is_set()):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WorkerUnavailable("рабочий процесс не ответил в отведенное время")
            if self._conn.poll(min(remaining, 0.1)):
                return self._conn.recv()
        raise WorkerUnavailable("разделение говорящих остановлено")

    def _ensure_worker(self, cancel: threading.Event | None) -> None:
        if self._closed.is_set():
            raise WorkerUnavailable("рабочий процесс закрыт")
        if self._proc is not None and self._proc.is_alive():
            return
        self._kill_worker()
        if self._ctx is None:
            methods = multiprocessing.get_all_start_methods()
            self._ctx = multiprocessing.get_context(
                "forkserver" if "forkserver" in methods else "spawn"
            )
        parent, child = self._ctx.Pipe()
        try:
            proc = self._ctx.Process(
                target=_worker_main,
                args=(self._settings_kwargs, self._fn, child),
                daemon=True,
            )
            proc.start()
        except Exception as exc:
            parent.close()
            child.close()
            raise WorkerUnavailable(f"не удалось запустить рабочий процесс: {exc}") from exc
        child.close()
        self._proc = proc
        self._conn = parent
        try:
            kind, _payload = self._receive(60, cancel)
        except EOFError as exc:
            self._kill_worker()
            raise WorkerUnavailable("рабочий процесс завершился при запуске") from exc
        if kind != "ready":
            self._kill_worker()
            raise WorkerUnavailable("не удалось загрузить модели разделения говорящих")

    def _kill_worker(self) -> None:
        if self._proc is not None:
            if self._proc.is_alive():
                self._proc.terminate()
            self._proc.join(timeout=0.5)
            if self._proc.is_alive():
                self._proc.kill()
                self._proc.join(timeout=0.5)
            self._proc = None
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def run(
        self,
        waveform: np.ndarray,
        *,
        num_speakers: int | None,
        threshold: float,
        timeout_s: float,
        cancel: threading.Event | None = None,
    ) -> Diarization:
        """Выполнить разделение говорящих; при сбое поднять WorkerUnavailable."""
        contiguous = np.ascontiguousarray(waveform, dtype=np.float32)
        with self._lock:
            try:
                self._ensure_worker(cancel)
                request_id = secrets.token_hex(16)
                shm = shared_memory.SharedMemory(create=True, size=contiguous.nbytes)
                try:
                    # Reserve tmpfs pages before writing, otherwise Linux may raise SIGBUS.
                    fd = getattr(shm, "_fd", -1)
                    if fd >= 0 and hasattr(os, "posix_fallocate"):
                        os.posix_fallocate(fd, 0, contiguous.nbytes)
                    shared = np.ndarray(contiguous.shape, dtype=np.float32, buffer=shm.buf)
                    shared[:] = contiguous
                    self._conn.send(
                        ("run", request_id, shm.name, contiguous.shape, num_speakers, threshold)
                    )
                    kind, received, payload = self._receive(timeout_s, cancel)
                    if received != request_id:
                        raise WorkerUnavailable("ответ получен для другого задания")
                finally:
                    shm.close()
                    with contextlib.suppress(FileNotFoundError):
                        shm.unlink()
            except BaseException:
                # A late reply must never be readable by the next job.
                self._kill_worker()
                raise
        if kind != "ok":
            raise WorkerUnavailable(f"ошибка разделения говорящих: {payload}")
        turns, count = payload
        return Diarization(
            turns=tuple(SpeakerTurn(start, end, speaker) for start, end, speaker in turns),
            num_speakers=count,
            source="model",
        )

    def submit(
        self,
        waveform: np.ndarray,
        *,
        num_speakers: int | None,
        threshold: float,
        timeout_s: float,
        cancel: threading.Event | None = None,
    ) -> concurrent.futures.Future[Diarization]:
        """Запустить разделение в фоновом потоке, ждущем ответ процесса.

        Поток блокируется на канале (без GIL), поэтому цикл событий и
        поток распознавания продолжают работать.
        """
        future: concurrent.futures.Future[Diarization] = concurrent.futures.Future()

        def waiting() -> None:
            try:
                future.set_result(
                    self.run(
                        waveform,
                        num_speakers=num_speakers,
                        threshold=threshold,
                        timeout_s=timeout_s,
                        cancel=cancel,
                    )
                )
            except BaseException as exc:
                future.set_exception(exc)

        threading.Thread(target=waiting, daemon=True, name="diarize-wait").start()
        return future

    def close(self) -> None:
        """Остановить рабочий процесс (завершить и дождаться)."""
        self._closed.set()
        if self._lock.acquire(timeout=1.5):
            try:
                self._kill_worker()
            finally:
                self._lock.release()
