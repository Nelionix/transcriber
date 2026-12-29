"""Release identity shared by the Windows and Android builders."""

import hashlib
import os
import subprocess
import time
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"][
    "version"
]
RELEASE = os.getenv("TRANSCRIBER_RELEASE", "0") == "1"
if os.getenv("TRANSCRIBER_RELEASE", "0") not in {"0", "1"}:
    raise ValueError("TRANSCRIBER_RELEASE must be 0 or 1")


def git(*args):
    return subprocess.check_output(
        ["git", "-C", ROOT, *args], text=True, stderr=subprocess.DEVNULL
    ).strip()


def identity():
    try:
        if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
            raise ValueError("Not a Transcriber checkout")
        revision = git("rev-parse", "HEAD")
        dirty = bool(git("status", "--porcelain"))
        epoch = int(git("show", "-s", "--format=%ct", "HEAD"))
    except (OSError, ValueError, subprocess.CalledProcessError):
        if RELEASE:
            raise RuntimeError("Release builds require a Git checkout") from None
        return "source", 315532800
    if dirty:
        if RELEASE:
            raise RuntimeError("Release builds require a clean checkout")
        revision += "-dirty"
    return revision, epoch


REVISION, EPOCH = identity()
SHORT = REVISION[:12] + ("-dirty" if REVISION.endswith("-dirty") else "")
TITLE = f"Transcriber {VERSION} · {SHORT}"
os.environ.setdefault("SOURCE_DATE_EPOCH", str(EPOCH))


def zip_entry(name):
    stamp = max(315532800, int(os.environ["SOURCE_DATE_EPOCH"]))
    entry = ZipInfo(str(name).replace("\\", "/"), time.gmtime(stamp)[:6])
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    entry.compress_type = ZIP_DEFLATED
    return entry


def checksum(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    path.with_name(path.name + ".sha256").write_text(
        f"{digest}  {path.name}\n", "ascii"
    )
