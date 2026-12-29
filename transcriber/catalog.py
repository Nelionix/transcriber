"""Каталог GigaAM и TinyASR. Источники и SHA-256 закреплены в weights.json."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .config import Settings
from .storage import save_document

Progress = Callable[[int, int], None]
_RELEASES = json.loads(Path(__file__).with_name("weights.json").read_text(encoding="utf-8"))
_TINY = _RELEASES["tinyasr"]
_LAST = "last-model.json"
_TYPES = {
    "e2e-rnnt": (
        "E2E RNN-T",
        "Учитывает контекст фразы. С пунктуацией и заглавными буквами.",
    ),
    "e2e-ctc": ("E2E CTC", "Текст с пунктуацией и заглавными буквами за один проход."),
    "rnnt": (
        "RNN-T",
        "Учитывает контекст фразы. Без пунктуации.",
    ),
    "ctc": ("CTC", "За один проход, без пунктуации."),
}


@dataclass(frozen=True)
class Model:
    version: str
    kind: str

    @property
    def id(self) -> str:
        if self.version == "tinyasr":
            return f"tinyasr-{self.kind}"
        return f"gigaam-{self.version}-{self.kind}"

    @property
    def title(self) -> str:
        if self.version == "tinyasr":
            return f"TinyASR · {_TINY['languages'][self.kind][2]}"
        return f"GigaAM {self.version} {_TYPES[self.kind][0]}"

    @property
    def description(self) -> str:
        if self.version == "tinyasr":
            return f"{self.title}. INT4, локально на CPU. Пакет {self.pack}."
        return _TYPES[self.kind][1]

    @property
    def precisions(self) -> tuple[str, ...]:
        if self.version == "tinyasr":
            return ("int4",)
        return ("fp32", "fp16", "int8") if self.version == "v4" else ("fp32", "int8")

    @property
    def source(self) -> str:
        release = _RELEASES[self.version]
        return f"{release['source']}/tree/{release['revision']}"

    @property
    def language(self) -> str:
        return str(_TINY["languages"][self.kind][0])

    @property
    def pack(self) -> str:
        return str(_TINY["languages"][self.kind][1])

    def directory(self, root: Path, precision: str) -> Path:
        if self.version == "tinyasr":
            return root / "tinyasr"
        return root / f"{self.id}-{precision}"

    def files(self, precision: str) -> dict[str, tuple[int, str]]:
        if self.version == "tinyasr":
            return {self.pack: _TINY["files"][self.pack], "tinyasr.wasm": _TINY["wasm"]}
        suffix = ".onnx" if precision == "fp32" else f".{precision}.onnx"
        # v4 объединяет обе головы CTC и использует общий кодировщик RNN-T.
        if self.version == "v4":
            prefix = "v4_" + self.kind.split("-")[-1]
            head = prefix + ("_e2e" if self.kind.startswith("e2e") else "")
            vocab = head
        else:
            prefix = head = "v3_" + self.kind.replace("-", "_")
            vocab = head if self.kind.startswith("e2e") else "v3"
        parts = (
            [prefix]
            if self.kind.endswith("ctc")
            else [prefix + "_encoder", head + "_decoder", head + "_joint"]
        )
        names = ["config.json", vocab + "_vocab.txt", *(part + suffix for part in parts)]
        return {name: _RELEASES[self.version]["files"][name] for name in names}

    def variants(self, root: Path) -> Iterator[dict[str, Any]]:
        for precision in self.precisions:
            files = self.files(precision)
            directory = self.directory(root, precision)
            yield {
                "precision": precision,
                "bytes": sum(size for size, _ in files.values()),
                "installed": all(_has_size(directory / n, size) for n, (size, _) in files.items()),
            }


MODELS = {
    f"gigaam-{version}-{kind}": Model(version, kind) for version in ("v4", "v3") for kind in _TYPES
}
MODELS.update({f"tinyasr-{key}": Model("tinyasr", key) for key in _TINY["languages"]})


def selected(model: str, precision: str) -> Model:
    if model not in MODELS:
        raise ValueError("Неизвестная модель распознавания")
    item = MODELS[model]
    if precision not in item.precisions:
        raise ValueError(f"{item.title} не поддерживает эту точность")
    return item


def runtime_settings(base: Settings, model: str, precision: str) -> Settings:
    entry = selected(model, precision)
    target = replace(base, model=model, precision=precision)
    if entry.version == "tinyasr":
        return replace(target, vad="silero-vad", device="cpu")
    return target


def last_working(defaults: Settings) -> Settings:
    try:
        saved = json.loads((defaults.models_dir / _LAST).read_text(encoding="utf-8"))
        model = selected(saved["model"], saved["precision"])
        return replace(defaults, model=model.id, precision=saved["precision"])
    except (OSError, ValueError, TypeError, KeyError):
        return defaults


def remember(settings: Settings) -> bool:
    data = {"model": settings.model, "precision": settings.precision}
    try:
        save_document(settings.models_dir / _LAST, json.dumps(data) + "\n", overwrite=True)
        return True
    except OSError as exc:
        logging.getLogger("transcriber").warning("Не удалось сохранить выбор модели: %s", exc)
        return False


def _has_size(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def downloads_disabled() -> bool:
    return any(
        os.environ.get(flag, "").upper() in {"1", "TRUE", "YES", "ON"}
        for flag in ("HF_HUB_OFFLINE", "TRANSCRIBER_OFFLINE")
    )


def ensure_weights(settings: Settings, progress: Progress | None = None) -> Path:
    """Проверить и при необходимости восстановить файлы до передачи движку."""
    model = selected(settings.model, settings.precision)
    files = model.files(settings.precision)
    release = _RELEASES[model.version]
    folder = model.directory(settings.models_dir, settings.precision)
    return _files(folder, files, release, settings.offline or settings.private, progress)


def detector_dir(settings: Settings, vad: str) -> Path:
    return settings.models_dir / str(_RELEASES[vad]["directory"])


def detector_size(vad: str) -> int:
    return sum(int(size) for size, _ in _RELEASES[vad]["files"].values())


def detector_files(vad: str) -> list[str]:
    return [f"{_RELEASES[vad]['directory']}/{name}" for name in _RELEASES[vad]["files"]]


def detector_ready(settings: Settings, vad: str) -> bool:
    folder = detector_dir(settings, vad)
    return all(
        _has_size(folder / name, size) for name, (size, _) in _RELEASES[vad]["files"].items()
    )


def ensure_detector(settings: Settings, vad: str, progress: Progress | None = None) -> Path:
    release = _RELEASES[vad]
    return _files(
        detector_dir(settings, vad),
        release["files"],
        release,
        settings.offline or settings.private,
        progress,
    )


def _files(
    folder: Path,
    files: dict[str, tuple[int, str]],
    release: dict[str, Any],
    offline: bool,
    progress: Progress | None,
) -> Path:
    total = sum(size for size, _ in files.values())
    done = 0
    for name, (size, digest) in files.items():
        dest = folder / name
        if _has_size(dest, size):
            with dest.open("rb") as current:
                if hashlib.file_digest(current, "sha256").hexdigest() == digest:
                    done += size
                    continue
        if offline or downloads_disabled():
            raise ValueError(
                f"Проверьте {name}. Скачайте модель в каталоге или через models download."
            )
        if name == "tinyasr.wasm":
            url = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{release['runtime']}/web/{name}"
        else:
            remote = f"models/{name}" if release is _TINY else name
            url = f"{release['source']}/resolve/{release['revision']}/{remote}"
        if progress:
            progress(done, total)
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            path = Path(temp) / name
            check = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=60) as response, path.open("wb") as file:
                while block := response.read(1024**2):
                    if file.tell() + len(block) > size:
                        raise ValueError(f"Неверный размер файла {name}")
                    file.write(block)
                    check.update(block)
                    if progress:
                        progress(done + file.tell(), total)
                if file.tell() != size or check.hexdigest() != digest:
                    raise ValueError(f"Файл {name} не прошёл проверку SHA-256")
            os.replace(path, dest)
        done += size
    return folder
