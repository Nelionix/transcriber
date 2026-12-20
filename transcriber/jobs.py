"""One local transcription at a time, with cancellation before publication."""

from __future__ import annotations

import dataclasses
import logging
import secrets
import threading
from datetime import UTC, datetime
from typing import Literal

from .config import limit_text
from .service import Control, Transcriber, Transcript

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


class JobManager:
    _MAX_FINISHED = 20

    def __init__(self, transcriber: Transcriber, *, max_upload_bytes: int) -> None:
        self._transcriber = transcriber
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
        audio: bytes,
        *,
        filename: str,
        vad: str | None = None,
        timestamps: bool | None = None,
        speakers: bool | None = None,
        num_speakers: int | None = None,
        save: bool = True,
    ) -> Job:
        if len(audio) > self._max_upload_bytes:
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
                args=(job, control, audio, filename, vad, timestamps, speakers, num_speakers, save),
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
        audio: bytes,
        filename: str,
        vad: str | None,
        timestamps: bool | None,
        speakers: bool | None,
        num_speakers: int | None,
        save: bool,
    ) -> None:
        with self._lock:
            job.status = "running"

        def report(fraction: float) -> None:
            with self._lock:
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
                self._finished.append(job)
                del self._finished[: -self._MAX_FINISHED]
                self._inflight = self._control = None
                self._idle.set()

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            if self._inflight and self._inflight.id == job_id and self._control:
                return self._control.cancel()
            return False

    def get(self, job_id: str) -> Job | None:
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
        if worker:
            worker.join(timeout_s)
        with self._lock:
            if self._inflight and self._control and self._control.cancel():
                logger.warning("Задание %s прервано при остановке сервера", self._inflight.id)
