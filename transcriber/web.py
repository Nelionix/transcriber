"""Веб-интерфейс: сервер FastAPI и запуск с открытием браузера."""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import pathlib
import secrets
import threading
import time
import typing
import webbrowser
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import asdict
from urllib.parse import quote, urlsplit

import fastapi
import uvicorn
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, audio, catalog, diarize, markdown, voices
from .config import Settings
from .documents import FORMATS, Document, Replacement
from .engine import Engine
from .jobs import BusyError, Job, JobManager
from .service import Transcriber
from .upload import TooLarge, read_upload

logger = logging.getLogger("transcriber.web")

_STATIC_DIR = pathlib.Path(__file__).resolve().parent / "static"
_MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
_TIMESTAMP_VALUES = {"true": True, "1": True, "on": True, "false": False, "0": False, "off": False}
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HOST_HTTP_MESSAGES = {404: "Запись не найдена", 405: "Метод не поддерживается"}
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "media-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)


def _file_response(path: pathlib.Path, media_type: str) -> FileResponse:
    """Ответ с файлом и запретом кеширования."""
    response = FileResponse(path, media_type=media_type)
    response.headers["Cache-Control"] = "no-cache"
    return response


def _host_without_port(host_header: str) -> str:
    """Имя хоста из заголовка Host: без порта, в нижнем регистре, IPv6 без скобок."""
    host = host_header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end != -1 else host
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host


def _content_disposition(title: str) -> str:
    """Заголовок Content-Disposition без CR/LF и кавычек (защита в глубину)."""
    filename = f"{title}.md"
    fallback = filename.encode("ascii", "replace").decode("ascii")
    for char in '"\\;\r\n':
        fallback = fallback.replace(char, "_")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _static_path(name: str) -> pathlib.Path | None:
    """Безопасный путь к статическому файлу (без выхода за папку static)."""
    if "/" in name or "\\" in name or name.startswith("."):
        return None
    path = _STATIC_DIR / name
    return path if path.is_file() else None


async def _json_body(request: fastapi.Request, limit: int = 8 * 1024**2) -> bytearray:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise fastapi.HTTPException(415, "Ожидался JSON")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise fastapi.HTTPException(413, "Слишком большой документ")
        body.extend(chunk)
    return body


def create_app(
    settings: Settings,
    *,
    transcriber: Transcriber | None = None,
    engine: Engine | None = None,
    start_model_loading: bool = True,
    allowed_hosts: typing.Sequence[str] | None = None,
) -> fastapi.FastAPI:
    """Собрать приложение: движок, конвейер, очередь заданий и маршруты.

    allowed_hosts переопределяет список разрешенных хостов Host-заголовка
    (для тестов и инструментов); по умолчанию при loopback-адресе сервера
    разрешены только 127.0.0.1, localhost и ::1.
    """
    default_settings = settings
    if engine is None:
        engine = Engine(settings)
    if transcriber is None:
        transcriber = Transcriber(settings, engine=engine)
    gate = threading.Lock()
    public_origin = os.environ.get("TRANSCRIBER_PUBLIC_ORIGIN", "").rstrip("/")
    password = os.environ.get("TRANSCRIBER_PASSWORD", "")
    remote = settings.host.lower() not in _LOOPBACK_HOSTS or bool(public_origin or password)
    origin_parts = urlsplit(public_origin)
    if remote and (
        not password
        or not public_origin.startswith("https://")
        or not origin_parts.hostname
        or origin_parts.username is not None
        or origin_parts.query
        or origin_parts.fragment
        or origin_parts.path
        or origin_parts.port == 0
    ):
        raise ValueError(
            "Для сетевого доступа задайте TRANSCRIBER_PASSWORD и TRANSCRIBER_PUBLIC_ORIGIN с HTTPS"
        )
    authorization = b"Basic " + base64.b64encode(f"transcriber:{password}".encode())
    manager = JobManager(transcriber, max_upload_bytes=settings.max_upload_bytes)

    manager.lifetime = 60 if settings.private else settings.retention * 60
    transfer: dict[str, object] | None = None
    model_error: str | None = None

    def begin_model(
        target: Settings,
        *,
        activate: bool,
        startup: bool = False,
        download: bool = False,
        speakers: bool = False,
        extra_vad: bool = False,
    ) -> bool:
        """Один и тот же шлюз для старта, выбора модели и приёма записи."""
        nonlocal transfer, model_error
        if not gate.acquire(blocking=False):
            return False
        if manager.busy:
            gate.release()
            return False
        model_error = None
        transfer = {"id": target.model, "precision": target.precision, "activate": activate}

        def stage(label: str) -> None:
            if transfer is not None:
                transfer.update(stage=label, done=0, total=0)

        def report(done: int, total: int) -> None:
            if transfer is not None:
                transfer.update(done=done, total=total)

        def prepare() -> None:
            nonlocal settings, engine, transfer, model_error
            try:
                if download or not activate:
                    stage("Загрузка модели")
                    catalog.ensure_weights(target, report)
                    if not activate and not download:
                        return
                    stage("Детектор речи")
                    for vad in target.vad_options if extra_vad else (target.vad,):
                        catalog.ensure_detector(target, vad, report)
                    if speakers:
                        stage("Разделение говорящих")
                        diarize.ensure_models(target)
                    if not activate:
                        return
                stage("Проверка модели")
                candidate = engine if startup else Engine(target, progress=report)
                assert candidate is not None
                if startup:
                    candidate.progress = report
                candidate.warm_up()
                if not startup:
                    transcriber.activate(target, candidate)
                    settings, engine = target, candidate
                    app.state.settings, app.state.engine = settings, engine
                if not settings.private and not catalog.remember(target):
                    model_error = "Модель работает, но сохранить выбор в папке models не удалось."
            except Exception:
                logger.exception("Ошибка подготовки %s (%s)", target.model, target.precision)
                model_error = (
                    f"Не удалось подготовить {target.model} ({target.precision.upper()}). "
                    "Проверьте файлы модели и свободное место."
                )
            finally:
                transfer = None
                gate.release()

        threading.Thread(target=prepare, daemon=True, name="transcriber-model").start()
        return True

    @asynccontextmanager
    async def lifespan(app: fastapi.FastAPI) -> AsyncIterator[None]:
        if start_model_loading:
            entry = catalog.selected(settings.model, settings.precision)
            if any(
                v["installed"] and v["precision"] == settings.precision
                for v in entry.variants(settings.models_dir)
            ) and catalog.detector_ready(settings, settings.vad):
                begin_model(settings, activate=True, startup=True)
            logger.info("Сервер запущен на http://%s:%d", settings.host, settings.port)

        def unload_idle() -> None:
            if not settings.idle_minutes or not gate.acquire(blocking=False):
                return
            try:
                if manager.busy:
                    engine.used = time.monotonic()
                elif (
                    engine.ready
                    and not engine.standby
                    and time.monotonic() - engine.used >= 60 * settings.idle_minutes
                ):
                    transcriber.close()
                    engine.unload()
            finally:
                gate.release()

        async def purge() -> None:
            while True:
                await asyncio.sleep(5)
                manager.expire()
                if settings.idle_minutes:
                    await asyncio.to_thread(unload_idle)

        task = asyncio.create_task(purge())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        # Дожидаемся выполняющегося задания в пределах отпущенного времени:
        # благодаря атомарной записи файл результата либо полный, либо его нет.
        await asyncio.to_thread(manager.stop, settings.shutdown_grace_s)
        # Остановить рабочий процесс разделения говорящих.
        transcriber.close()

    app = fastapi.FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.engine = engine
    app.state.transcriber = transcriber
    app.state.jobs = manager

    if allowed_hosts is None:
        allowed = None if remote else _LOOPBACK_HOSTS
    else:
        allowed = frozenset(_host_without_port(h) for h in allowed_hosts)

    @app.middleware("http")
    async def host_origin_guard(
        request: fastapi.Request,
        call_next: typing.Callable[[fastapi.Request], typing.Awaitable[fastapi.Response]],
    ) -> fastapi.Response:
        """Отклонять чужие Host и Origin (защита от CSRF и DNS rebinding)."""
        if allowed is not None:
            request_host = _host_without_port(request.headers.get("host", ""))
            if request_host not in allowed:
                return JSONResponse({"error": "Запрос отклонен"}, status_code=403)
        origin = request.headers.get("origin")
        host = request.headers.get("host", "").lower()
        expected_origin = public_origin if remote else f"{request.url.scheme}://{host}"
        if (origin and origin.lower() != expected_origin.lower()) or (
            remote and host != urlsplit(public_origin).netloc.lower()
        ):
            return JSONResponse({"error": "Запрос отклонен"}, status_code=403)
        if remote and not secrets.compare_digest(
            request.headers.get("authorization", "").encode(), authorization
        ):
            return JSONResponse(
                {"error": "Требуется вход"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Transcriber"'},
            )
        return await call_next(request)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception(
        request: fastapi.Request, exc: StarletteHTTPException
    ) -> fastapi.Response:
        """Единый формат ошибок HTTP: JSON с русским сообщением."""
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail else None
        message = detail or _HOST_HTTP_MESSAGES.get(exc.status_code, "Ошибка запроса")
        return JSONResponse({"error": message}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_exception(
        request: fastapi.Request, exc: RequestValidationError
    ) -> fastapi.Response:
        """Единый формат ошибок проверки запроса: JSON с русским сообщением."""
        return JSONResponse({"error": "Неверный формат запроса"}, status_code=400)

    @app.middleware("http")
    async def security_headers(
        request: fastapi.Request,
        call_next: typing.Callable[[fastapi.Request], typing.Awaitable[fastapi.Response]],
    ) -> fastapi.Response:
        """Добавить заголовки безопасности к каждому ответу."""
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = _CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/api/ready")
    def readiness() -> fastapi.Response:
        return JSONResponse({"ready": engine.ready}, status_code=200 if engine.ready else 503)

    @app.get("/api/health")
    def health() -> dict[str, object]:
        """Состояние сервера: модель, детекторы речи, лимит размера."""
        speaker_files = diarize.model_status(settings)
        return {
            "status": "ok",
            "offline": settings.offline or settings.private or catalog.downloads_disabled(),
            "private": settings.private,
            "encrypted_resume": bool(settings.recovery_password),
            "retention_s": manager.lifetime,
            "device": getattr(engine, "device", "cpu"),
            "threads": settings.threads,
            "standby": getattr(engine, "standby", False),
            "memory_mib": settings.memory_mib,
            "ready": engine.ready,
            "loading": transfer is not None or engine.loading,
            "transfer": transfer,
            "model_error": model_error,
            "model": {
                "id": settings.model,
                "version": catalog.MODELS[settings.model].version,
                "label": markdown.model_label(settings.model, settings.precision),
                "precision": settings.precision,
            },
            "vad": {
                "default": settings.vad,
                "options": [
                    {
                        "id": vad_id,
                        "label": markdown.vad_label(vad_id),
                        "installed": catalog.detector_ready(settings, vad_id),
                        "bytes": catalog.detector_size(vad_id),
                        "files": catalog.detector_files(vad_id),
                    }
                    for vad_id in settings.vad_options
                ],
            },
            "speakers": {
                "default": settings.speakers,
                **speaker_files,
                "max": settings.max_speakers,
                "ready": bool(speaker_files["installed"] and getattr(engine, "diarization_ready", False)),
            },
            "max_upload_bytes": settings.max_upload_bytes,
            "max_pcm_bytes": settings.max_pcm_bytes,
            "busy": manager.busy or gate.locked(),
            "version": __version__,
        }

    @app.post("/api/doctor")
    def doctor() -> dict:
        from .diagnostics import report

        if not gate.acquire(blocking=False):
            raise fastapi.HTTPException(409, "Дождитесь завершения операции.")
        try:
            if manager.busy:
                raise fastapi.HTTPException(409, "Дождитесь завершения расшифровки.")
            return report(settings)
        finally:
            gate.release()

    @app.get("/api/models")
    def list_models() -> list[dict[str, object]]:
        return [
            {
                "id": item.id,
                "title": item.title,
                "description": item.description,
                "version": item.version,
                "source": item.source,
                "variants": list(item.variants(settings.models_dir)),
            }
            for item in catalog.MODELS.values()
        ]

    @app.post("/api/models/{model}/{precision}")
    def prepare_model(
        model: str,
        precision: str,
        activate: bool = True,
        download: bool = False,
        speakers: bool = False,
        extra_vad: bool = False,
    ) -> fastapi.Response:
        try:
            target = catalog.runtime_settings(default_settings, model, precision)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if catalog.MODELS[model].version == "tinyasr":
            extra_vad = False
        if (download or not activate) and (
            settings.offline or settings.private or catalog.downloads_disabled()
        ):
            return JSONResponse(
                {"error": "В офлайн-режиме доступны только установленные модели."}, status_code=403
            )
        if not begin_model(
            target, activate=activate, download=download, speakers=speakers, extra_vad=extra_vad
        ):
            return JSONResponse({"error": "Дождитесь окончания текущей операции"}, status_code=409)
        return JSONResponse({"id": model, "precision": precision}, status_code=202)

    ai_gate = threading.Lock()

    @app.get("/api/ai/settings")
    def ai_settings() -> dict[str, typing.Any]:
        from .assistant import remembered

        if settings.private:
            raise fastapi.HTTPException(403, "Ассистент отключён в приватном режиме")
        return remembered(settings.models_dir).model_dump()

    @app.post("/api/ai/{action}")
    async def local_ai(action: str, request: fastapi.Request) -> fastapi.Response:
        from .assistant import Connection, Query, Search, available, generate, manage, rank

        if action not in ("models", "generate", "rank", "load", "unload", "memory"):
            raise fastapi.HTTPException(404, "Неизвестная операция")
        if settings.private:
            raise fastapi.HTTPException(403, "Ассистент отключён в приватном режиме")
        if not ai_gate.acquire(blocking=False):
            raise fastapi.HTTPException(409, "Дождитесь ответа ассистента")
        try:
            body = await _json_body(request)
            try:
                payload: Connection | Query | Search
                if action == "rank":
                    payload = Search.model_validate_json(body)
                elif action == "generate":
                    payload = Query.model_validate_json(body)
                else:
                    payload = Connection.model_validate_json(body)
            except ValueError as exc:
                raise fastapi.HTTPException(
                    400, "Проверьте порт, модель, текст и размер контекста"
                ) from exc
            try:
                if isinstance(payload, Search):
                    return JSONResponse(await asyncio.to_thread(rank, payload))
                if isinstance(payload, Connection):
                    if action != "models":
                        return JSONResponse(await asyncio.to_thread(manage, payload, action))
                    return JSONResponse(await asyncio.to_thread(available, payload))
                return JSONResponse(await asyncio.to_thread(generate, payload, settings.models_dir))
            except ValueError as exc:
                raise fastapi.HTTPException(400, str(exc)) from exc
        finally:
            ai_gate.release()

    @app.post("/api/live")
    async def live(request: fastapi.Request) -> fastapi.Response:
        import numpy as np

        if not engine.ready or manager.busy or not gate.acquire(blocking=False):
            raise fastapi.HTTPException(409, "Модель занята")
        try:
            async with asyncio.timeout(15):
                data = bytearray()
                async for part in request.stream():
                    if len(data) + len(part) > 16000 * 2 * 15:
                        raise fastapi.HTTPException(413, "Допустимо до 15 секунд PCM")
                    data.extend(part)
            if not data or len(data) % 2:
                raise fastapi.HTTPException(400, "Нужен PCM 16 бит")
            wave = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768

            def decode_live() -> str:
                return " ".join(seg.text for seg in engine.iter_segments(wave))

            return JSONResponse({"text": await asyncio.to_thread(decode_live)})
        except TimeoutError as exc:
            raise fastapi.HTTPException(408, "Время передачи истекло") from exc
        finally:
            gate.release()

    @app.post("/api/voice-sample")
    async def voice_sample(request: fastapi.Request) -> fastapi.Response:
        if settings.private or remote:
            raise fastapi.HTTPException(403, "Голосовые профили отключены")
        return await analyze_upload(request, voice=True)

    @app.post("/api/audio")
    async def inspect_audio(request: fastapi.Request, full: bool = False) -> fastapi.Response:
        return await analyze_upload(request, full=full)

    async def analyze_upload(
        request: fastapi.Request, *, full: bool = False, voice: bool = False
    ) -> fastapi.Response:
        if not gate.acquire(blocking=False):
            raise fastapi.HTTPException(409, "Сервер занят")
        try:
            if manager.busy:
                raise fastapi.HTTPException(409, "Дождитесь завершения расшифровки")
            with ExitStack() as resources:
                try:
                    async with asyncio.timeout(1800):
                        fields, _, source = await read_upload(
                            request, settings.max_upload_bytes, resources
                        )
                    if voice:
                        sample = voices.Sample.model_validate_json(fields.get("sample", ""))
                    else:
                        sound = audio.Sound.model_validate_json(fields.get("sound", "{}"))
                except TooLarge as exc:
                    raise fastapi.HTTPException(413, str(exc)) from exc
                except (TimeoutError, ValueError, LookupError) as exc:
                    if voice:
                        raise fastapi.HTTPException(400, "Проверьте согласие и границы фрагмента") from exc
                    raise fastapi.HTTPException(400, "Проверьте файл и настройки звука") from exc
                if voice:
                    try:
                        vector = await asyncio.to_thread(voices.embedding, settings, source, sample)
                    except diarize.DiarizationError as exc:
                        raise fastapi.HTTPException(409, "Установите модели разделения голосов") from exc
                    except (ValueError, RuntimeError) as exc:
                        raise fastapi.HTTPException(400, "Выберите фрагмент с отчётливой речью") from exc
                    return JSONResponse({"vector": vector}, headers={"Cache-Control": "no-store"})
                try:
                    return JSONResponse(
                        await asyncio.to_thread(audio.diagnose, source, sound, full, True)
                    )
                except audio.AudioDecodeError as exc:
                    raise fastapi.HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise fastapi.HTTPException(507, "Проверьте доступ к временной папке") from exc
        finally:
            gate.release()

    @app.post("/api/benchmark")
    async def benchmark(request: fastapi.Request) -> fastapi.Response:
        from .benchmark import Trial, run

        resources = ExitStack()

        if not gate.acquire(blocking=False):
            raise fastapi.HTTPException(409, "Сервер занят")
        try:
            if manager.busy:
                raise fastapi.HTTPException(409, "Дождитесь завершения расшифровки")
            try:
                async with asyncio.timeout(300):
                    fields, _, source = await read_upload(
                        request, settings.max_upload_bytes, resources
                    )
                trial = Trial.model_validate_json(fields.get("trial", ""))
            except TooLarge as exc:
                raise fastapi.HTTPException(413, str(exc)) from exc
            except (TimeoutError, ValueError, LookupError) as exc:
                raise fastapi.HTTPException(400, "Проверьте параметры теста и эталон") from exc
            try:
                return JSONResponse(await asyncio.to_thread(run, default_settings, source, trial))
            except ValueError as exc:
                raise fastapi.HTTPException(400, str(exc)) from exc
        finally:
            gate.release()
            resources.close()

    @app.post("/api/replace")
    async def replace_terms(request: fastapi.Request) -> fastapi.Response:
        try:
            change = Replacement.model_validate_json(await _json_body(request))
        except ValueError as exc:
            raise fastapi.HTTPException(400, "Проверьте документ") from exc
        try:
            await asyncio.to_thread(change.document.replace_terms, change.rules, change.redact)
        except ValueError as exc:
            raise fastapi.HTTPException(400, str(exc)) from exc
        return JSONResponse(change.document.model_dump())

    @app.post("/api/export/{fmt}")
    async def export(fmt: str, request: fastapi.Request) -> fastapi.Response:
        if fmt not in FORMATS:
            raise fastapi.HTTPException(400, "Неизвестный формат")
        try:
            document = Document.model_validate_json(await _json_body(request, 32 * 1024**2))
            data = await asyncio.to_thread(document.export, fmt)
        except ValidationError as exc:
            location = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
            raise fastapi.HTTPException(400, f"Проверьте поле {location or 'документа'}") from exc
        except ValueError as exc:
            raise fastapi.HTTPException(400, "Проверьте текст и метки времени") from exc
        return fastapi.Response(data, media_type="application/octet-stream")

    @app.post("/api/transcriptions")
    async def submit_job(request: fastapi.Request) -> fastapi.Response:
        if start_model_loading and not engine.ready:
            return JSONResponse({"error": "Модель еще не готова"}, status_code=503)
        if not gate.acquire(blocking=False):
            return JSONResponse({"error": "Сервер принимает другую запись"}, status_code=409)
        try:
            if manager.busy:
                return JSONResponse(
                    {"error": "Предыдущая транскрибация еще не завершена"}, status_code=409
                )
            with ExitStack() as resources:
                async with asyncio.timeout(1800):
                    return await read_and_submit(request, resources)
        except TimeoutError:
            return JSONResponse({"error": "Истекло время загрузки"}, status_code=408)
        except OSError:
            return JSONResponse(
                {"error": "Проверьте свободное место во временной папке"}, status_code=507
            )
        finally:
            gate.release()

    async def read_and_submit(request: fastapi.Request, resources: ExitStack) -> fastapi.Response:
        try:
            fields, upload_filename, audio_bytes = await read_upload(
                request, settings.max_upload_bytes, resources
            )
        except TooLarge as exc:
            return JSONResponse({"error": str(exc)}, status_code=413)
        except (ValueError, UnicodeError, LookupError):
            return JSONResponse({"error": "Неверный формат запроса"}, status_code=400)
        if (fields.get("model", settings.model), fields.get("precision", settings.precision)) != (
            settings.model,
            settings.precision,
        ):
            return JSONResponse({"error": "Модель изменилась. Проверьте выбор."}, status_code=409)
        if not upload_filename:
            return JSONResponse({"error": "Файл не передан"}, status_code=400)
        if not audio.size(audio_bytes):
            return JSONResponse({"error": "Файл пуст"}, status_code=400)

        vad = fields.get("vad")
        if settings.model.startswith("tinyasr-") and vad not in (None, "silero-vad"):
            return JSONResponse({"error": "TinyASR использует Silero VAD"}, status_code=400)
        if vad is not None and vad not in settings.vad_options:
            return JSONResponse({"error": f"Неизвестный детектор речи: {vad}"}, status_code=400)

        timestamps: bool | None = None
        timestamps_value = fields.get("timestamps")
        if timestamps_value:
            parsed_flag = _TIMESTAMP_VALUES.get(timestamps_value.lower())
            if parsed_flag is None:
                return JSONResponse(
                    {"error": "Неизвестное значение меток времени"}, status_code=400
                )
            timestamps = parsed_flag

        speakers: bool | None = None
        speakers_value = fields.get("speakers")
        if speakers_value:
            parsed_speakers = _TIMESTAMP_VALUES.get(speakers_value.lower())
            if parsed_speakers is None:
                return JSONResponse(
                    {"error": "Неизвестное значение переключателя говорящих"},
                    status_code=400,
                )
            speakers = parsed_speakers

        requested_speakers: int | None = None
        num_speakers_value = fields.get("num_speakers")
        if num_speakers_value and num_speakers_value != "auto":
            try:
                requested_speakers = int(num_speakers_value)
            except ValueError:
                requested_speakers = -1
            if not 1 <= requested_speakers <= settings.max_speakers:
                return JSONResponse(
                    {
                        "error": (
                            "Число говорящих должно быть „автоматически“ "
                            f"или целое от 1 до {settings.max_speakers}"
                        )
                    },
                    status_code=400,
                )

        save = _TIMESTAMP_VALUES.get(fields.get("save", "true").lower())
        if save is None:
            return JSONResponse({"error": "Неверный режим сохранения"}, status_code=400)
        resume = _TIMESTAMP_VALUES.get(fields.get("resume", "false").lower())
        if resume is None:
            return JSONResponse({"error": "Неверный режим восстановления"}, status_code=400)
        try:
            sound = audio.Sound.model_validate_json(fields.get("sound", "{}"))
        except ValueError:
            return JSONResponse({"error": "Проверьте настройки звука"}, status_code=400)
        if settings.private:
            resume = save = False
        owned = resources.pop_all()
        try:
            job = manager.submit(
                audio_bytes,
                filename=upload_filename,
                resources=owned,
                resume=resume,
                sound=sound,
                save=save,
                vad=vad,
                timestamps=timestamps,
                speakers=speakers,
                num_speakers=requested_speakers,
            )
        except BusyError as exc:
            owned.close()
            logger.warning("Задание отклонено: предыдущая транскрибация не завершена")
            return JSONResponse({"error": str(exc)}, status_code=409)
        except ValueError as exc:
            owned.close()
            return JSONResponse({"error": str(exc)}, status_code=400)
        except BaseException:
            owned.close()
            raise
        logger.info("Задание принято")
        return JSONResponse({"id": job.id}, status_code=202)

    @app.delete("/api/transcriptions/{job_id}")
    def forget_job(job_id: str) -> fastapi.Response:
        if not manager.forget(job_id):
            raise fastapi.HTTPException(404, "Нет завершённого задания")
        return fastapi.Response(status_code=204)

    @app.get("/api/transcriptions/{job_id}")
    def job_status(job_id: str) -> fastapi.Response:
        """Состояние задания: статус, ход выполнения и результат."""
        job = manager.get(job_id)
        if job is None:
            return JSONResponse({"error": "Запись не найдена"}, status_code=404)
        payload = _job_payload(job)
        if job.status in ("running", "queued"):
            payload.update(manager.usage.sample())
        return JSONResponse(payload)

    @app.post("/api/transcriptions/{job_id}/pause")
    async def pause(job_id: str, paused: bool = True) -> fastapi.Response:
        if not manager.pause(job_id, paused):
            raise fastapi.HTTPException(409, "Задание уже завершено")
        return JSONResponse({"paused": paused})

    @app.post("/api/transcriptions/{job_id}/cancel")
    def cancel_job(job_id: str) -> fastapi.Response:
        if manager.get(job_id) is None:
            return JSONResponse({"error": "Запись не найдена"}, status_code=404)
        if not manager.cancel(job_id):
            return JSONResponse({"error": "Обработка уже завершается"}, status_code=409)
        return JSONResponse({"status": "cancelling"}, status_code=202)

    @app.get("/api/transcriptions/{job_id}/download")
    def job_download(job_id: str) -> fastapi.Response:
        """Скачать сохраненный Markdown-файл расшифровки."""
        job = manager.get(job_id)
        if job is None or job.result is None:
            return JSONResponse({"error": "Запись не найдена"}, status_code=404)
        path = job.result.saved_path
        if path is not None and not path.is_file():
            return JSONResponse({"error": "Файл расшифровки не найден"}, status_code=404)
        return fastapi.Response(
            job.result.markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": _content_disposition(job.result.title)},
        )

    @app.get("/")
    def index() -> fastapi.Response:
        """Главная страница интерфейса."""
        page = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        if settings.private:
            page = page.replace('<html lang="ru"', '<html lang="ru" data-private="1"')
        if remote:
            page = page.replace('<html lang="ru"', '<html lang="ru" data-remote="1"')
        return fastapi.responses.HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/static/{name}")
    def static_file(name: str) -> fastapi.Response:
        """Статические файлы: сценарий, стили, значок."""
        if name == "index.html":
            return index()
        path = _static_path(name)
        if path is None:
            return JSONResponse({"error": "Запись не найдена"}, status_code=404)
        return _file_response(path, _MEDIA_TYPES.get(path.suffix, "application/octet-stream"))

    return app


def _job_payload(job: Job) -> dict[str, object]:
    """Сериализовать задание для ответа API."""
    result: dict[str, object] | None = None
    if job.result is not None:
        saved = str(job.result.saved_path) if job.result.saved_path is not None else ""
        result = {
            "title": job.result.title,
            "text": job.result.text,
            "timestamps": job.result.timestamps,
            "channel_mode": job.result.channel_mode,
            "overlaps": job.result.overlaps,
            "sound": job.result.sound.model_dump(),
            "vad_id": job.result.vad,
            "variant": job.result.model + ":" + job.result.precision,
            "peaks": job.result.peaks,
            "paragraphs": [asdict(p) for p in job.result.paragraphs],
            "markdown": job.result.markdown,
            "saved_path": saved,
            "duration_s": job.result.duration_s,
            "elapsed_s": job.result.elapsed_s,
            "model": markdown.model_label(job.result.model, job.result.precision),
            "vad": markdown.vad_label(job.result.vad),
            "speakers_enabled": job.result.speakers_enabled,
            "num_speakers": job.result.num_speakers,
            "speaker_shares": [
                {"speaker": speaker, "share": int(share)}
                for speaker, share in sorted((job.result.speaker_shares or {}).items())
            ],
            "speakers_note": job.result.speakers_note,
        }
    return {
        "id": job.id,
        "status": job.status,
        "progress": job.progress,
        "paused": job.paused_at is not None,
        "blocks": job.blocks,
        "reused": job.reused,
        "processed_s": job.processed_s,
        "eta_s": job.eta() if job.status == "running" else None,
        "error": job.error,
        "created_at": job.created_at.isoformat(),
        "result": result,
    }


def serve(settings: Settings, *, open_browser: bool = True) -> None:
    """Запустить сервер и открыть страницу в браузере."""
    app = create_app(settings)
    host = "[::1]" if settings.host == "::1" else settings.host
    url = (
        f"http://{host}:{settings.port}"
        if not os.environ.get("TRANSCRIBER_PUBLIC_ORIGIN")
        else os.environ["TRANSCRIBER_PUBLIC_ORIGIN"]
    )
    print(f"Страница транскрибации: {url} (остановка — Ctrl+C)")
    if open_browser:
        timer = threading.Timer(1.5, webbrowser.open, args=(url,))
        timer.daemon = True
        timer.start()
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level="warning",
        access_log=False,
        proxy_headers=False,
    )
