"""Интерфейс командной строки транскрибатора."""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import pathlib
import stat
import sys
import time
from collections.abc import Sequence

from . import __version__, catalog
from .assistant import PORTS, TASKS
from .config import Settings
from .documents import FORMATS, Document
from .engine import Engine
from .rules import dictionary
from .service import Transcriber, _title_from_filename
from .sound import CHANNELS, EFFECTS, PROFILES, Sound
from .storage import save_document

logger = logging.getLogger("transcriber")

_EXIT_OK = 0
_EXIT_FAILED = 1


def _positive_int(value: str) -> int:
    """argparse-тип: целое число не меньше 1."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Ожидалось целое число") from None
    if number < 1:
        raise argparse.ArgumentTypeError("Значение должно быть не меньше 1")
    return number


def _port_number(value: str) -> int:
    """argparse-тип: номер порта от 1 до 65535."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Ожидался номер порта") from None
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("Порт должен быть от 1 до 65535")
    return number


def _speakers_value(value: str) -> str:
    """argparse-тип поля числа говорящих: «auto» или целое от 1 до 20."""
    if value == "auto":
        return value
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "Число говорящих должно быть «auto» или целое от 1 до 20"
        ) from None
    if not 1 <= number <= 20:
        raise argparse.ArgumentTypeError("Число говорящих должно быть «auto» или целое от 1 до 20")
    return value


def _host_address(value: str) -> str:
    """argparse-тип: непустой адрес сервера."""
    address = value.strip()
    if not address:
        raise argparse.ArgumentTypeError("Адрес не может быть пустым")
    return address


def build_parser() -> argparse.ArgumentParser:
    """Собрать парсер аргументов командной строки."""
    parser = argparse.ArgumentParser(
        prog="transcriber",
        description="Локальная транскрибация речи с GigaAM и TinyASR.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    doctor = subparsers.add_parser("doctor", help="Проверить установку и модели локально, вывести отчёт JSON")
    doctor.add_argument("--model", choices=catalog.MODELS, metavar="MODEL")
    _add_precision(doctor)
    serve = subparsers.add_parser("serve", help="Запустить веб-интерфейс")
    _add_common_model_args(serve)
    serve.add_argument("--idle-minutes", type=_positive_int, help="Выгружать модели после простоя")
    serve.add_argument(
        "--retention-minutes", type=_positive_int, help="Срок хранения результатов в памяти"
    )
    serve.add_argument(
        "--host", type=_host_address, default=None, help="Адрес сервера (по умолчанию 127.0.0.1)"
    )
    serve.add_argument(
        "--port", type=_port_number, default=None, help="Порт сервера (по умолчанию 7641)"
    )
    serve.add_argument(
        "--no-browser", action="store_true", help="Не открывать браузер при запуске сервера"
    )

    files = subparsers.add_parser("files", help="Расшифровать аудиофайлы из командной строки")
    _add_common_model_args(files)
    diagnostic = subparsers.add_parser("diagnose", help="Проверить аудио без загрузки модели")
    diagnostic.add_argument("input", type=pathlib.Path)
    diagnostic.add_argument(
        "--full", action="store_true", help="Проверить декодирование всей дорожки"
    )
    for command in (files, diagnostic):
        command.add_argument(
            "--profile", choices=PROFILES, default="original", help="Профиль обработки звука"
        )
        command.add_argument(
            "--channel",
            choices=CHANNELS,
            default="both",
            help="Автовыбор, как в записи, левый, правый, моно или раздельно",
        )
        command.add_argument(
            "--track", type=_positive_int, default=1, help="Номер звуковой дорожки с единицы"
        )
        for effect in EFFECTS:
            command.add_argument("--" + effect, action=argparse.BooleanOptionalAction, default=None)
    files.add_argument("inputs", nargs="+", help="Аудиофайлы для расшифровки")
    files.add_argument(
        "-o",
        "--output",
        default=None,
        help="Путь к файлу результата (один вход) или к папке (несколько входов)",
    )
    files.add_argument("--dictionary", type=pathlib.Path, help="Словарь замен в UTF-8")
    files.add_argument(
        "--redact", action="store_true", help="Скрыть распространённые персональные данные"
    )
    files.add_argument(
        "--resume", action="store_true", help="Сохранять и повторно использовать готовые блоки"
    )
    files.add_argument("--format", choices=FORMATS, default="md", help="Формат результата")
    files.add_argument("--timestamps", action="store_true", help="Добавить метки времени к абзацам")
    speakers_group = files.add_mutually_exclusive_group()
    speakers_group.add_argument(
        "--speakers",
        type=_speakers_value,
        default="auto",
        help="Распознавать говорящих: auto (автоматически) или число от 1 до 20",
    )
    speakers_group.add_argument(
        "--no-speakers", action="store_true", help="Не распознавать говорящих"
    )
    files.add_argument(
        "--overwrite",
        action="store_true",
        help="Разрешить перезапись существующих файлов результата",
    )
    ai = subparsers.add_parser("ai", help="Задать вопрос локальной LLM по расшифровке")
    ai.add_argument("input", type=pathlib.Path, nargs="?", help="Документ TXT или Markdown в UTF-8")
    ai.add_argument("--provider", choices=PORTS)
    ai.add_argument("--model", help="Имя локальной LLM")
    ai.add_argument("--port", type=_port_number)
    ai.add_argument("--context", type=_positive_int, help="Размер контекста в токенах")
    ai.add_argument("--list-models", action="store_true")
    ai.add_argument("--task", choices=TASKS, default="brief")
    instruction = ai.add_mutually_exclusive_group()
    instruction.add_argument("--ask", help="Вопрос по тексту")
    instruction.add_argument("--prompt", help="Своя инструкция")
    instruction.add_argument("--template", type=pathlib.Path, help="Шаблон инструкции в UTF-8")
    ai.add_argument("-o", "--output", type=pathlib.Path, help="Сохранить ответ в новый файл")
    watch = subparsers.add_parser("watch", help="Автоматическая расшифровка папки")
    watch.add_argument("folder", type=pathlib.Path)
    watch.add_argument("-o", "--output", type=pathlib.Path, required=True)
    watch.add_argument("--formats", nargs="+", choices=FORMATS, default=["md"])
    watch.add_argument("--obsidian", type=pathlib.Path)
    watch.add_argument(
        "--profile", choices=["meeting", "dictation", "subtitles", "channels"], default="meeting"
    )
    watch.add_argument("--priority", choices=["oldest", "newest", "shortest"], default="oldest")
    watch.add_argument("--template", default="{stem}-{hash}")
    watch.add_argument("--interval", type=_positive_int, default=5)
    watch.add_argument("--once", action="store_true")
    watch.add_argument("--resume", action="store_true")
    watch.add_argument(
        "--restore-missing",
        action="store_true",
        help="Повторно создать отсутствующие результаты без замены имеющихся файлов",
    )
    _add_common_model_args(watch)
    bench = subparsers.add_parser("benchmark", help="Сравнить установленные модели")
    _resources(bench)
    bench.add_argument("input", type=pathlib.Path)
    bench.add_argument("--model", action="append", required=True, metavar="ID:PRECISION")
    bench.add_argument("--reference", type=pathlib.Path, help="Эталонный текст в UTF-8")
    bench.add_argument("--priority", choices=("speed", "memory", "accuracy"), default="speed")
    bench.add_argument("--start", type=float, default=0)
    bench.add_argument("--end", type=float)
    models = subparsers.add_parser("models", help="Каталог и выбор GigaAM и TinyASR")
    actions = models.add_subparsers(dest="action")
    actions.add_parser("list", help="Показать размеры, источники и выбранную модель")
    for action, help_text in (("download", "Скачать и проверить"), ("use", "Проверить и выбрать")):
        command = actions.add_parser(action, help=help_text)
        command.add_argument("model", choices=catalog.MODELS, metavar="MODEL")
        _add_precision(command)
        if action == "download":
            command.add_argument(
                "--with-speakers", action="store_true", help="Скачать модели разделения говорящих"
            )
            command.add_argument(
                "--vad",
                choices=Settings().vad_options,
                default=Settings().vad,
                help="Добавить детектор речи к стандартному Silero VAD",
            )
    return parser


def _add_precision(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--precision",
        choices=("fp32", "fp16", "int8", "int4"),
        type=str.lower,
        help="Точность весов (INT4 для TinyASR, FP16 для GigaAM v4)",
    )
    group.add_argument(
        "--int8",
        dest="precision",
        action="store_const",
        const="int8",
        help="Сокращение для --precision int8",
    )


def _resources(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--device",
        choices=("cpu", "cuda", "directml", "auto"),
        default="cpu",
        help="Устройство ASR",
    )
    parser.add_argument(
        "--memory-mib",
        type=_positive_int,
        default=0,
        help="Порог RSS процесса перед распознаванием фрагмента",
    )
    parser.add_argument(
        "--threads",
        type=_positive_int,
        default=None,
        help="Число потоков ONNX Runtime (по умолчанию до 4)",
    )


def _add_common_model_args(parser: argparse.ArgumentParser) -> None:
    _resources(parser)
    parser.add_argument("--encrypt-resume", action="store_true", help="Шифровать контрольные точки")
    parser.add_argument(
        "--chunk-seconds", type=_positive_int, default=120, help="Размер блока от 5 до 600 секунд"
    )
    parser.add_argument(
        "--offline", action="store_true", help="Только локальные модели и соединения"
    )
    parser.add_argument(
        "--private", action="store_true", help="Офлайн без истории и автосохранения"
    )
    parser.add_argument("--max-upload-mib", type=_positive_int, help="Лимит файла в МиБ")
    parser.add_argument(
        "--max-pcm-mib", type=_positive_int, help="Лимит декодированного звука в МиБ"
    )
    parser.add_argument(
        "--vad",
        choices=Settings().vad_options,
        default=None,
        help="Детектор речи: silero-vad или gigaam-vad",
    )
    parser.add_argument(
        "--model",
        choices=catalog.MODELS,
        metavar="MODEL",
        default=None,
        help="Модель из каталога transcriber models",
    )
    _add_precision(parser)


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI; возвращает код завершения."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if not argv_list:
        argv_list = ["serve"]
    if argv_list[0] not in (
        "files",
        "diagnose",
        "doctor",
        "ai",
        "benchmark",
        "watch",
        "serve",
        "models",
        "-h",
        "--help",
        "--version",
    ):
        argv_list = ["files", *argv_list]
    parser = build_parser()
    args = parser.parse_args(argv_list)
    from .privacy import configure

    if args.command == "watch" and args.private:
        parser.error("Постоянная очередь несовместима с приватным режимом")
    if args.command in ("serve", "files", "watch"):
        args.offline |= args.private
        if args.encrypt_resume:
            import getpass

            if args.private:
                parser.error("В приватном режиме восстановление отключено")
            args.recovery_password = getpass.getpass("Пароль контрольных точек (от 12 символов): ")
            if len(args.recovery_password) < 12:
                parser.error("Нужен пароль от 12 символов")
            if args.command in ("files", "watch"):
                args.resume = True
        if args.private and args.command == "files" and (args.resume or not args.output):
            parser.error("--private для files требует явный -o и несовместим с --resume")
        if args.offline and (
            getattr(args, "host", None) not in (None, "localhost", "127.0.0.1", "::1")
            or os.getenv("TRANSCRIBER_PUBLIC_ORIGIN")
        ):
            parser.error("Офлайн-режим допускает только локальный запуск")
    configure(getattr(args, "offline", False), getattr(args, "private", False))
    if not 5 <= getattr(args, "chunk_seconds", 120) <= 600:
        parser.error("--chunk-seconds должен быть от 5 до 600")
    if getattr(args, "resume", False) and getattr(args, "redact", False):
        parser.error("Для обезличивания отключите --resume, чтобы не сохранять исходный текст")
    if args.command in ("diagnose", "files"):
        if args.track > 128:
            parser.error("--track должен быть от 1 до 128")
        args.sound = Sound.model_validate({key: getattr(args, key) for key in Sound.model_fields})
    if args.command == "doctor":
        from .diagnostics import report

        last = catalog.last_working(Settings(offline=True))
        model_id = args.model or last.model
        precision = args.precision or (
            catalog.MODELS[model_id].precisions[0] if args.model else last.precision
        )
        try:
            diagnosis = report(catalog.runtime_settings(last, model_id, precision))
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(diagnosis, ensure_ascii=False, indent=2))
        return _EXIT_OK if diagnosis["ok"] else _EXIT_FAILED
    if args.command == "diagnose":
        from .audio import diagnose

        try:
            if not args.input.is_file():
                raise ValueError("Файл не найден")
            print(
                json.dumps(
                    diagnose(args.input, args.sound, args.full), ensure_ascii=False, indent=2
                )
            )
            return _EXIT_OK
        except (OSError, ValueError) as exc:
            logger.error("%s", exc)
            return _EXIT_FAILED
    if args.command == "ai":
        return _cmd_ai(args)
    if args.command == "benchmark":
        from .benchmark import Trial, run

        try:
            reference = args.reference.read_text(encoding="utf-8-sig") if args.reference else ""
            trial = Trial(
                variants=args.model,
                priority=args.priority,
                reference=reference,
                start=args.start,
                end=args.end,
            )
            settings = Settings(
                device=args.device,
                memory_mib=args.memory_mib,
                threads=args.threads or Settings().threads,
            )
            if not args.input.is_file():
                raise ValueError("Файл не найден")
            result = run(settings, args.input.resolve(), trial)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return _EXIT_OK
        except (OSError, ValueError) as exc:
            logger.error("Ошибка теста: %s", exc)
            return 1
    last = catalog.last_working(Settings())
    if args.command == "models" and args.action in (None, "list"):
        for item in catalog.MODELS.values():
            print(f"{item.id}  —  {item.description}")
            for variant in item.variants(last.models_dir):
                precision = variant["precision"]
                mark = "*" if (item.id, precision) == (last.model, last.precision) else " "
                status = " · на диске" if variant["installed"] else ""
                print(f"  {mark} {precision.upper():4}  {variant['bytes'] / 1e6:.1f} МБ{status}")
        print(
            "* Выбрана при запуске. GigaAM (onnx-asr) и TinyASR (TelegramMessenger), проверка SHA-256."
        )
        for source in dict.fromkeys(item.source for item in catalog.MODELS.values()):
            print(source)
        return _EXIT_OK
    args.precision = args.precision or (
        catalog.MODELS[args.model].precisions[0] if args.model else last.precision
    )
    args.model = args.model or last.model
    try:
        model = catalog.selected(args.model, args.precision)
        if model.version == "tinyasr" and getattr(args, "vad", None) == "gigaam-vad":
            raise ValueError("TinyASR использует Silero VAD")
    except ValueError as exc:
        parser.error(str(exc))
    if args.command == "models":
        settings = Settings(model=args.model, precision=args.precision, speakers=False)
        print(f"{model.title} · {args.precision.upper()} · {model.source}", flush=True)
        try:
            if args.action == "download":
                path = catalog.ensure_weights(settings, _download_progress)
                catalog.ensure_detector(settings, settings.vad, _download_progress)
                if args.vad != settings.vad:
                    catalog.ensure_detector(settings, args.vad, _download_progress)
                if args.with_speakers:
                    from . import diarize

                    diarize.ensure_models(settings)
                print(f"SHA-256 проверен. Модель в {path}")
            else:
                Engine(settings, progress=_download_progress).warm_up()
                if not catalog.remember(settings):
                    return _EXIT_FAILED
                print(f"Выбрана {model.title} ({settings.precision.upper()})")
        except Exception as exc:
            logger.error("Ошибка подготовки модели: %s", exc)
            return _EXIT_FAILED
        return _EXIT_OK
    if args.command == "watch":
        import sqlite3

        from .watch import watch_folder

        try:
            return watch_folder(_settings_from_args(args), args)
        except KeyboardInterrupt:
            return 130
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.error("Ошибка наблюдения за папкой: %s", exc)
            return 1
    return _cmd_serve(args) if args.command == "serve" else _cmd_files(args)


def _download_progress(done: int, total: int) -> None:
    if sys.stderr.isatty():
        print(
            f"\rЗагрузка {done / 1e6:.1f} из {total / 1e6:.1f} МБ",
            end="\n" if done == total else "",
            file=sys.stderr,
            flush=True,
        )


def _settings_from_args(args: argparse.Namespace) -> Settings:
    """Собрать настройки из аргументов; отсутствующие берутся из значений по умолчанию."""
    defaults = Settings()
    return Settings(
        model=args.model if args.model is not None else defaults.model,
        precision=args.precision or defaults.precision,
        vad=args.vad if args.vad is not None else defaults.vad,
        recovery_password=getattr(args, "recovery_password", ""),
        private=getattr(args, "private", False),
        offline=getattr(args, "offline", False),
        device=args.device,
        memory_mib=args.memory_mib,
        idle_minutes=getattr(args, "idle_minutes", 0) or 0,
        retention=getattr(args, "retention_minutes", None) or 0,
        host=args.host if getattr(args, "host", None) is not None else defaults.host,
        port=args.port if getattr(args, "port", None) is not None else defaults.port,
        timestamps=getattr(args, "timestamps", False) or defaults.timestamps,
        speakers=defaults.speakers
        if _speakers_setting(args) is None
        else bool(_speakers_setting(args)),
        num_speakers=_num_speakers_setting(args),
        threads=args.threads or defaults.threads,
        chunk_seconds=getattr(args, "chunk_seconds", 120),
        max_upload_bytes=(
            args.max_upload_mib * 1024**2 if args.max_upload_mib else defaults.max_upload_bytes
        ),
        max_pcm_bytes=(args.max_pcm_mib * 1024**2 if args.max_pcm_mib else defaults.max_pcm_bytes),
    )


def _speakers_setting(args: argparse.Namespace) -> bool | None:
    """Настройки говорящих из аргументов файлов; для serve значения нет."""
    if not hasattr(args, "speakers"):
        return None
    return not getattr(args, "no_speakers", False)


def _num_speakers_setting(args: argparse.Namespace) -> int | None:
    """Ручное число говорящих из аргументов файлов; None — автоматически."""
    if not hasattr(args, "speakers") or getattr(args, "no_speakers", False):
        return None
    if args.speakers == "auto":
        return None
    return int(args.speakers)


def _cmd_serve(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    logger.info(
        "Запуск сервера на http://%s:%d (модель %s, %s)",
        settings.host,
        settings.port,
        settings.model,
        settings.precision,
    )
    web = importlib.import_module("transcriber.web")  # ленивый импорт: модуль добавляет веб-агент

    try:
        web.serve(settings, open_browser=not args.no_browser)
    except (ValueError, OSError) as exc:
        logger.error("Не удалось запустить сервер: %s", exc)
        return _EXIT_FAILED
    return _EXIT_OK


def _cmd_ai(args: argparse.Namespace) -> int:
    from .assistant import Connection, Query, available, generate, remembered

    root = Settings().models_dir
    last = remembered(root)
    provider = args.provider or last.provider
    same = provider == last.provider and (not args.port or args.port == last.port)
    try:
        cfg = Connection(
            provider=provider,
            port=args.port or (last.port if same else PORTS[provider]),
            model=args.model or (last.model if same else ""),
            context=args.context or (last.context if same else 8192),
        )
        if args.list_models:
            print("\n".join(available(cfg)))
            return _EXIT_OK
        if not args.input:
            raise ValueError("Укажите файл расшифровки или --list-models")
        if args.output and args.output.exists():
            raise ValueError(f"Файл уже существует: {args.output}")
        prompt = args.ask or args.prompt or ""
        if args.template:
            with args.template.open(encoding="utf-8-sig") as template:
                prompt = template.read(8001)
        task = "chat" if args.ask else "custom" if args.template or args.prompt else args.task
        with args.input.open(encoding="utf-8-sig") as source:
            text = source.read(2_000_001)
        query = Query(connection=cfg, task=task, text=text, prompt=prompt)
        result = generate(query, root)
        if args.output:
            save_document(args.output, result["answer"] + "\n")
        else:
            print(result["answer"])
        return _EXIT_OK
    except (OSError, ValueError) as exc:
        from pydantic import ValidationError

        logger.error(
            "Ошибка ассистента: %s",
            "Проверьте параметры и размер текста." if isinstance(exc, ValidationError) else exc,
        )
        return 1


def _cmd_files(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    engine = Engine(settings)
    transcriber = Transcriber(settings, engine=engine)
    inputs = [pathlib.Path(p) for p in args.inputs]
    try:
        rules = args.dictionary.read_text(encoding="utf-8-sig") if args.dictionary else ""
        dictionary(rules)
    except (OSError, ValueError) as exc:
        logger.error("Ошибка словаря: %s", exc)
        return 1
    original = args.format == "md" and not rules and not args.redact
    multiple = len(inputs) > 1
    overwrite = getattr(args, "overwrite", False)
    output = pathlib.Path(args.output) if args.output else None
    # Несколько входов или существующая папка -o — режим папки;
    # в остальных случаях -o указывает на файл результата.
    dir_mode = output is not None and (multiple or output.is_dir())
    failures = 0
    written: set[pathlib.Path] = set()
    remembered = False
    try:
        for number, path in enumerate(inputs, 1):
            try:
                stem = f"Обезличено-{number}" if args.redact else _title_from_filename(path.name)
                target = output
                if dir_mode and output is not None:
                    target = output / f"{stem}.{args.format}"
                if target is not None:
                    if target.exists() and any(
                        item.exists() and item.samefile(target) for item in inputs
                    ):
                        raise ValueError("Нельзя заменять исходную запись расшифровкой")
                    if target.resolve() in written:
                        raise ValueError("Две записи имеют одно имя результата")
                    if target.exists() and not overwrite:
                        raise FileExistsError(
                            f"Файл уже существует: {target}. Для замены добавьте --overwrite"
                        )
                started = time.perf_counter()
                if not path.is_file():
                    raise ValueError(f"Файл не найден: {path}")
                with path.open("rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Ожидался обычный файл")
                    if info.st_size > settings.max_upload_bytes:
                        raise ValueError("Файл больше допустимого размера")
                    audio_bytes = (
                        source.read(info.st_size + 1)
                        if info.st_size <= 16 * 1024**2
                        else path.resolve()
                    )
                    if isinstance(audio_bytes, bytes) and len(audio_bytes) != info.st_size:
                        raise ValueError("Размер записи изменился во время чтения")
                transcript = transcriber.transcribe(
                    audio_bytes,
                    filename=path.name,
                    resume=args.resume,
                    defer_cleanup=args.resume,
                    sound=args.sound,
                    save=target is None and original,
                    speakers=_speakers_setting(args),
                    num_speakers=_num_speakers_setting(args),
                )
                del audio_bytes
                if not remembered and not settings.private:
                    catalog.remember(settings)
                    remembered = True
                out_path = transcript.saved_path
                if target is not None or not original:
                    data: str | bytes = transcript.markdown
                    if not original:
                        document = Document.from_transcript(transcript)
                        document.replace_terms(rules, args.redact)
                        data = document.export(args.format)
                    destination = target or settings.data_dir / f"{stem}.{args.format}"
                    out_path = save_document(
                        destination,
                        data,
                        overwrite=overwrite and target is not None,
                        unique=target is None,
                    )
                    written.add(out_path.resolve())
                if args.resume:
                    transcript.finish_export()
                if transcript.speakers_note:
                    logger.warning("%s", transcript.speakers_note)
                duration = transcript.duration_s
                elapsed = time.perf_counter() - started
                speed = duration / elapsed if elapsed > 0 else 0.0
                speakers_part = (
                    f", говорящих: {transcript.num_speakers}"
                    if transcript.num_speakers is not None
                    else ""
                )
                speed_text = (
                    f"в {speed:.1f} раза быстрее реального времени"
                    if speed >= 1.0
                    else f"скорость {speed:.2f} от реального времени"
                )
                print(
                    "Готово"
                    if settings.private
                    else f"{path.name}: сохранено в {out_path} "
                    f"(длительность {duration:.0f} с, обработка {elapsed:.0f} с{speakers_part},"
                    f" {speed_text})"
                )
            except Exception as exc:
                failures += 1
                if settings.private:
                    print("Ошибка обработки записи", file=sys.stderr)
                else:
                    logger.error("Ошибка при обработке %s: %s", path, exc)
    finally:
        close = getattr(transcriber, "close", None)
        if close is not None:
            close()
    return _EXIT_OK if failures == 0 else _EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
