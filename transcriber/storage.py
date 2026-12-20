"""Publish complete UTF-8 documents once, without a check-then-write race."""

from __future__ import annotations

import ctypes
import errno
import os
import secrets
import sys
from pathlib import Path

_UNSUPPORTED = {
    errno.EPERM,
    errno.ENOTSUP,
    errno.EOPNOTSUPP,
    errno.EACCES,
    errno.EXDEV,
    errno.EINVAL,
    errno.ENOSYS,
}


def _publish_new(tmp: Path, target: Path) -> None:
    try:
        os.link(tmp, target)
        return
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise

    # Atomic no-replace rename also works on Linux filesystems without links.
    # A normal POSIX rename would silently replace a concurrent writer.
    if os.name == "nt":
        os.rename(tmp, target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, os.fsencode(tmp), -100, os.fsencode(target), 1)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rc = libc.renamex_np(os.fsencode(tmp), os.fsencode(target), 4)
    else:
        raise OSError(errno.ENOTSUP, "Нет безопасного способа создать файл", target)
    if rc:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def save_document(
    path: Path, text: str | bytes, *, overwrite: bool = False, unique: bool = False
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{secrets.token_hex(12)}.tmp"
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8") if isinstance(text, str) else text)
            handle.flush()
            os.fsync(handle.fileno())
        target = path
        counter = 2
        while True:
            try:
                if overwrite:
                    os.replace(tmp, target)
                else:
                    _publish_new(tmp, target)
                return target
            except FileExistsError:
                if not unique:
                    raise
                target = path.with_name(f"{path.stem}-{counter}{path.suffix}")
                counter += 1
    finally:
        tmp.unlink(missing_ok=True)
