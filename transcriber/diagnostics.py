"""Local support report. Never include raw paths, exception text or user settings."""

import base64
import hashlib
import json
import platform
import shutil
import subprocess
import sys
from dataclasses import replace
from importlib import metadata
from pathlib import Path

from . import __version__, catalog, diarize
from .config import Settings


def _digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _runtime(root: Path) -> str:
    try:
        index = json.loads((root / "integrity.json").read_text("utf-8"))
        if (
            not isinstance(index, dict)
            or not {"desktop.py", "python.exe", "ffmpeg.exe"} <= index.keys()
        ):
            return "invalid"
        for name, digest in index.items():
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()) or _digest(path).hex() != digest:
                return "invalid"
    except (OSError, ValueError, RuntimeError):
        return "invalid"
    return "ok"


def installation() -> str:
    root = Path(sys.executable).parent
    if root.name == "runtime" and (root / "python312._pth").exists():
        return _runtime(root)
    try:
        package = metadata.distribution("transcriber")
        verified = 0
        for file in package.files or ():
            if (
                file.parts[0] != "transcriber"
                or not file.hash
                or file.hash.mode != "sha256"
            ):
                continue
            digest = _digest(Path(str(package.locate_file(file))))
            if base64.urlsafe_b64encode(digest).decode().rstrip("=") != file.hash.value:
                return "invalid"
            verified += 1
        return "ok" if verified else "source"
    except (metadata.PackageNotFoundError, OSError, ValueError):
        return "invalid"


def _tool(name: str) -> str:
    executable = shutil.which(name)
    if not executable:
        return "missing"
    try:
        subprocess.run(
            [executable, "-version"],
            check=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return "invalid"
    return "ok"


def report(settings: Settings) -> dict:
    local = replace(settings, offline=True)
    checks = {
        "installation": installation(),
        "ffmpeg": _tool("ffmpeg"),
        "ffprobe": _tool("ffprobe"),
    }
    for label, verify in (
        ("weights", lambda: catalog.ensure_weights(local)),
        ("detector", lambda: catalog.ensure_detector(local, local.vad)),
    ):
        try:
            verify()
            checks[label] = "ok"
        except (OSError, ValueError, KeyError):
            checks[label] = "missing_or_invalid"
    status = diarize.model_status(local)
    checks["speakers"] = (
        "invalid" if status["damaged"] else "optional" if status["missing"] else "ok"
    )
    # Allowlist the entire payload. No system identifiers, logs, model choices or audio metadata.
    return {
        "version": __version__,
        "system": {"win32": "Windows", "linux": "Linux", "darwin": "macOS"}.get(
            sys.platform, "other"
        ),
        "python": ".".join(platform.python_version_tuple()[:2]),
        "checks": checks,
        "ok": all(v in ("ok", "source", "optional") for v in checks.values()),
    }
