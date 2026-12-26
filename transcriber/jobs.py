"""One local transcription at a time, with cancellation before publication."""

from __future__ import annotations

import dataclasses
import logging
import secrets
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Literal

import psutil

from .audio import Media, size
from .config import limit_text
from .service import Control, Transcriber, Transcript
from .sound import Sound

logger = logging.getLogger("transcriber")


class BusyError(RuntimeError):
    """Previous transcription is still active."""


@dataclasses.dataclass(slots=True)
class Job:
    id: str
    status: Literal["queued", "running", "done", "error", "cancelled"]
    progress: float
    error: str | None
    result: Transcript | None
    created_at: datetime
    started: float = dataclasses.field(default_factory=time.monotonic)
    finished_at: float = 0
    paused_at: float | None = None
    paused_s: float = 0
    blocks: int = 0
    reused: int = 0
    processed_s: float = 0

    def eta(self) -> int | None:
        if self.progress <= 0.02 or self.progress >= 1:
            return None
        elapsed = (self.paused_at or time.monotonic()) - self.started - self.paused_s
        return round(elapsed * (1 - self.progress) / (self.progress - 0.02))


class Usage:
    """Sample server and child processes without sleeping inside request handlers."""

    def __init__(self) -> None:
        self.process = psutil.Process()
        self.prev: dict[int, float] = {}
        self.when = time.monotonic()

    def sample(self) -> dict[str, int]:
        now = time.monotonic()
        current = {}
        memory = 0
        for proc in [self.process, *self.process.children(recursive=True)]:
            try:
                cpu = proc.cpu_times()
                current[proc.pid] = cpu.user + cpu.system
                memory += proc.memory_info().rss
            except psutil.Error:
                continue
        delta = sum(max(0, t - self.prev.get(pid, t)) for pid, t in current.items())
        usage = delta / max(0.001, now - self.when)
        self.when, self.prev = now, current
        return {"cpu": round(100 * usage), "ram_mib": round(memory / 1024**2)}


class JobManager:
    _MAX_FINISHED = 20

    def __init__(self, transcriber: Transcriber, *, max_upload_bytes: int) -> None:
        self.lifetime = 0
        self._transcriber = transcriber
        self.usage = Usage()
        self._max_upload_bytes = max_upload_bytes
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._idle = threading.Event()
        self._idle.set()
        self._inflight: Job | None = None
        self._control: Control | None = None
        self._finished: list[Job] = []
        self._stopping = False

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._inflight is not None or self._stopping

    def submit(
        self,
        audio: Media,
        *,
        filename: str,
        vad: str | None = None,
        timestamps: bool | None = None,
        speakers: bool | None = None,
        num_speakers: int | None = None,
        save: bool = True,
        resume: bool = False,
        sound: Sound | None = None,
        resources: ExitStack | None = None,
    ) -> Job:
        if size(audio) > self._max_upload_bytes:
            raise ValueError(f"Файл больше {limit_text(self._max_upload_bytes)}")
        with self._lock:
            if self._inflight is not None or self._stopping:
                raise BusyError("Предыдущая транскрибация еще не завершена")
            job = Job(secrets.token_urlsafe(16), "queued", 0.0, None, None, datetime.now(UTC))
            control = Control()
            self._control = control
            self._inflight = job
            self._idle.clear()
            worker = threading.Thread(
                target=self._process,
                daemon=True,
                name="transcriber-jobs",
                args=(
                    job,
                    control,
                    audio,
                    filename,
                    vad,
                    timestamps,
                    speakers,
                    num_speakers,
                    save,
                    resume,
                    sound,
                    resources,
                ),
            )
            self._worker = worker
            try:
                worker.start()
            except Exception:
                self._inflight = self._control = self._worker = None
                self._idle.set()
                raise
            return job

    def _process(
        self,
        job: Job,
        control: Control,
        audio: Media,
        filename: str,
        vad: str | None,
        timestamps: bool | None,
        speakers: bool | None,
        num_speakers: int | None,
        save: bool,
        resume: bool,
        sound: Sound | None,
        resources: ExitStack | None,
    ) -> None:
        with self._lock:
            job.status = "running"

        def report(fraction: float) -> None:
            with self._lock:
                job.blocks, job.reused, job.processed_s = (
                    control.blocks,
                    control.reused,
                    control.processed_s,
                )
                job.progress = max(job.progress, min(1.0, fraction))

        result = None
        error = None
        try:
            result = self._transcriber.transcribe(
                audio,
                filename=filename,
                vad=vad,
                timestamps=timestamps,
                speakers=speakers,
                num_speakers=num_speakers,
                progress=report,
                save=save,
                control=control,
                resume=resume,
                sound=sound,
            )
        except (ValueError, RuntimeError) as exc:
            error = str(exc)
        except OSError:
            error = "Не удалось сохранить файл. Проверьте права доступа и свободное место."
            logger.exception("Ошибка файловой системы")
        except Exception:
            error = "Внутренняя ошибка при транскрибации"
            logger.exception("Ошибка транскрибации")
        finally:
            if resources:
                try:
                    resources.close()
                except OSError:
                    logger.warning("Не удалось удалить временный файл")
            with self._lock:
                if control.event.is_set():
                    job.status = "cancelled"
                elif result is None:
                    job.error = error or "Обработка прервана"
                    job.status = "error"
                else:
                    job.result = result
                    job.progress = 1.0
                    job.status = "done"
                job.finished_at = time.monotonic()
                self._finished.append(job)
                del self._finished[: -self._MAX_FINISHED]
                self._inflight = self._control = None
                self._idle.set()

    def pause(self, job_id: str, paused: bool) -> bool:
        with self._lock:
            job = self._inflight
            if not job or job.id != job_id or not self._control or not self._control.pause(paused):
                return False
            if paused and job.paused_at is None:
                job.paused_at = time.monotonic()
            elif not paused and job.paused_at is not None:
                job.paused_s += time.monotonic() - job.paused_at
                job.paused_at = None
            return True

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            if self._inflight and self._inflight.id == job_id and self._control:
                return self._control.cancel()
            return False

    def expire(self) -> None:
        if self.lifetime:
            with self._lock:
                cutoff = time.monotonic() - self.lifetime
                self._finished[:] = [j for j in self._finished if j.finished_at > cutoff]

    def forget(self, job_id: str) -> bool:
        with self._lock:
            for job in self._finished:
                if job.id == job_id:
                    self._finished.remove(job)
                    return True
            return False

    def get(self, job_id: str) -> Job | None:
        self.expire()
        with self._lock:
            if self._inflight is not None and self._inflight.id == job_id:
                return dataclasses.replace(self._inflight)
            return next((dataclasses.replace(j) for j in self._finished if j.id == job_id), None)

    def wait(self, timeout_s: float | None = None) -> None:
        self._idle.wait(timeout_s)

    def stop(self, timeout_s: float | None = None) -> None:
        with self._lock:
            self._stopping = True
            worker = self._worker
            if self._control and self._inflight and self._inflight.paused_at:
                self._control.cancel()
        if worker:
            worker.join(timeout_s)
        with self._lock:
            if self._inflight and self._control and self._control.cancel():
                logger.warning("Задание %s прервано при остановке сервера", self._inflight.id)
