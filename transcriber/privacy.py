"""Process-wide offline policy for the command-line application."""

import ipaddress
import logging
import os
import re
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

import psutil


def _local(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in ("localhost", None, ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if event in {"socket.connect", "socket.sendto", "socket.bind", "socket.sendmsg"}:
        if args[0].family not in (socket.AF_INET, socket.AF_INET6):
            return
        address = args[-1]
        host = address[0] if isinstance(address, tuple) else address
    elif event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        host = args[0]
    else:
        return
    if not _local(host):
        raise PermissionError("Внешние соединения отключены")


def configure(offline: bool, private: bool) -> None:
    os.environ.update(HF_HUB_DISABLE_TELEMETRY="1", DO_NOT_TRACK="1")
    if private:
        logging.disable(logging.CRITICAL)
    if offline:
        os.environ.update(HF_HUB_OFFLINE="1", TRANSCRIBER_OFFLINE="1")
        sys.addaudithook(_audit)
    clean_stale()


def temporary() -> tempfile.TemporaryDirectory[str]:
    return tempfile.TemporaryDirectory(prefix=f"transcriber-{os.getpid()}-input-")


def clean_stale() -> None:
    # Only remove files with our fixed names, owned by this user, after process exit.
    for folder in Path(tempfile.gettempdir()).glob("transcriber-*-*"):
        if not re.fullmatch(r"transcriber-\d{1,9}-input-[a-z0-9_]{8}", folder.name):
            continue
        pid = folder.name.split("-")[1]
        try:
            if not pid.isdecimal() or len(pid) > 9 or psutil.pid_exists(int(pid)):
                continue
            if folder.is_symlink() or folder.resolve() != folder or not folder.is_dir():
                continue
            if hasattr(os, "getuid") and folder.stat().st_uid != os.getuid():
                continue
            for name in ("media", "audio"):
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            continue
