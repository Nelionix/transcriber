"""One local consumer per output folder. Rebuild work from stable inputs on restart."""

import argparse
import hashlib
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .config import Settings
from .documents import Document
from .service import Transcriber, _title_from_filename
from .sound import Sound
from .storage import save_document

MEDIA = set(
    [
        ".wav",
        ".mp3",
        ".m4a",
        ".aac",
        ".aiff",
        ".ogg",
        ".oga",
        ".opus",
        ".flac",
        ".mp4",
        ".mov",
        ".mkv",
        ".webm",
        ".wma",
        ".amr",
        ".3gp",
    ]
)
logger = logging.getLogger("transcriber")


def scan(folder: Path) -> dict[Path, tuple[int, int]]:
    files = {}
    for path in folder.iterdir():
        try:
            if path.suffix.lower() not in MEDIA or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            if stat.st_size:
                files[path] = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            continue
    return files


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def export(target: Path, data: str | bytes) -> None:
    if target.is_file() and not target.is_symlink():
        expected = hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()
        if digest(target) == expected:
            return
    save_document(target, data)


def watch_folder(settings: Settings, args: argparse.Namespace) -> int:
    folder = args.folder.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    template = args.template
    if not template or re.search(
        r'[{}\\/:*?"<>|]', re.sub(r"\{(stem|date|hash|profile)\}", "", template)
    ):
        raise ValueError("Недопустимый шаблон имени")
    profile = args.profile
    group = repr(
        (
            settings.model,
            settings.precision,
            settings.vad,
            profile,
            sorted(set(args.formats)),
            template,
            str(args.obsidian.resolve()) if args.obsidian else "",
        )
    )
    service = Transcriber(settings)
    try:
        with closing(sqlite3.connect(output / ".transcriber.sqlite3", timeout=1)) as db:
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.execute("BEGIN EXCLUSIVE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY,"
                "stamp INT,size INT,hash TEXT)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,name TEXT,state TEXT)")
            db.execute("UPDATE jobs SET state='waiting' WHERE state='running'")
            db.commit()
            retry: dict[str, float] = {}
            # A cache hit is valid only in this process and for a limited time.
            verified: dict[Path, tuple[int, int, float]] = {}
            previous = scan(folder)
            while True:
                time.sleep(args.interval)
                current = scan(folder)
                stable = [p for p in current if current[p] == previous.get(p)]
                previous = current
                verified = {p: v for p, v in verified.items() if p in current}
                stable.sort(
                    key=lambda p: current[p][int(args.priority == "shortest")],
                    reverse=args.priority == "newest",
                )
                failed = False
                queue: dict[str, tuple[Path, str, str, bool]] = {}
                for path in stable:
                    stamp, size = current[path]
                    try:
                        if size > settings.max_upload_bytes:
                            raise ValueError("Файл слишком большой")
                        row = db.execute(
                            "SELECT hash FROM files WHERE path=? AND stamp=? AND size=?",
                            (str(path), stamp, size),
                        ).fetchone()
                        stat = path.stat()
                        fingerprint = (stat.st_ino, stat.st_ctime_ns)
                        known = verified.get(path)
                        now = time.monotonic()
                        if row and known and known[:2] == fingerprint and now < known[2]:
                            checksum = row[0]
                        else:
                            checksum = digest(path)
                            verified[path] = (*fingerprint, now + 300)
                        key = hashlib.sha256((group + checksum).encode()).hexdigest()
                        name = template.format(
                            stem=path.stem,
                            hash=checksum[:12],
                            date=datetime.fromtimestamp(stamp / 1e9).date(),
                            profile=profile,
                        )
                        name = _title_from_filename(name + ".txt")
                        db.execute(
                            "INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
                            (str(path), stamp, size, checksum),
                        )
                        db.execute(
                            "INSERT OR IGNORE INTO jobs VALUES (?,?,'waiting')",
                            (key, name),
                        )
                        name, status = db.execute(
                            "SELECT name,state FROM jobs WHERE id=?", (key,)
                        ).fetchone()
                        if status == "done":
                            targets = [output / f"{name}.{fmt}" for fmt in args.formats]
                            if args.obsidian:
                                targets.append(args.obsidian / f"{name}.md")
                            if all(p.is_file() for p in targets):
                                continue
                            if not args.restore_missing:
                                failed = True
                                if time.monotonic() >= retry.get(key, 0):
                                    logger.warning(
                                        "%s: нет результата. Используйте --restore-missing",
                                        name,
                                    )
                                    retry[key] = time.monotonic() + 300
                                continue
                        queue.setdefault(
                            key,
                            (
                                path,
                                checksum,
                                _title_from_filename(name + ".txt"),
                                status == "done",
                            ),
                        )
                    except (OSError, ValueError) as exc:
                        failed = True
                        logger.warning("%s: %s", path.name, exc)
                db.commit()
                for key, (path, checksum, name, restoring) in queue.items():
                    if time.monotonic() < retry.get(key, 0):
                        continue
                    if not restoring:
                        db.execute("UPDATE jobs SET state='running' WHERE id=?", (key,))
                    db.commit()
                    try:
                        if path.is_symlink() or digest(path) != checksum:
                            raise ValueError("Исходник изменился")
                        result = service.transcribe(
                            path,
                            filename=path.name,
                            save=False,
                            resume=args.resume,
                            defer_cleanup=args.resume,
                            speakers=profile in ("meeting", "channels"),
                            timestamps=profile != "dictation",
                            sound=Sound(channel="separate" if profile == "channels" else "both"),
                        )
                        if digest(path) != checksum:
                            raise ValueError("Файл изменился во время работы")
                        document = Document.from_transcript(result)
                        document.title = name
                        for fmt in dict.fromkeys(args.formats):
                            if restoring and (output / f"{name}.{fmt}").is_file():
                                continue
                            export(
                                output / f"{name}.{fmt}",
                                document.export(fmt),
                            )
                        if args.obsidian and not (
                            restoring and (args.obsidian / f"{name}.md").is_file()
                        ):
                            export(args.obsidian / f"{name}.md", document.export("md"))
                        if args.resume:
                            result.finish_export()
                        status = "done"
                        logger.info("Готово: %s", name)
                    except (OSError, RuntimeError, ValueError) as exc:
                        logger.error("Ошибка задания %s: %s", name, exc)
                        failed = True
                        status = "done" if restoring else "failed"
                        retry[key] = time.monotonic() + 300
                    db.execute("UPDATE jobs SET state=? WHERE id=?", (status, key))
                    db.commit()
                if args.once:
                    return int(failed or len(stable) != len(current))
    finally:
        service.close()
