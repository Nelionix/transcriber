"""Opt-in, per-recording ASR checkpoints. Never store audio or deserialize executable data."""

import contextlib
import hashlib
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel

from .audio import Media
from .paragraphs import Segment
from .storage import save_document


class Block(BaseModel):
    segments: list[Segment]
    count: int | None
    note: str | None
    overlaps: tuple[tuple[float, float], ...] = ()


class Journal:
    def __init__(self, root: Path, source: Media, options: tuple[object, ...], password: str = ""):
        if isinstance(source, bytes):
            digest = hashlib.sha256(source)
        else:
            with source.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256")
        digest.update(repr(options).encode())
        self.box = None
        self.directory = (
            root / ".resume" / (digest.hexdigest() + (".encrypted" if password else ""))
        )
        if password:
            saltfile = self.directory / "salt"
            if not saltfile.exists():
                save_document(saltfile, os.urandom(16))
            key = hashlib.pbkdf2_hmac(
                "sha256", password.encode(), saltfile.read_bytes(), 600000, 32
            )
            self.box = AESGCM(key)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def read(self, start: int, checksum: str) -> Block | None:
        path = self.directory / f"{start}-{checksum}.json"
        try:
            data = path.read_bytes()
            if self.box:
                data = self.box.decrypt(data[:12], data[12:], path.name.encode())
            return Block.model_validate_json(data)
        except InvalidTag as exc:
            raise RuntimeError("Неверный пароль или повреждённая контрольная точка") from exc
        except (ValueError, FileNotFoundError):
            return None

    def write(self, start: int, checksum: str, block: Block) -> None:
        path = self.directory / f"{start}-{checksum}.json"
        data = block.model_dump_json().encode()
        if self.box:
            nonce = os.urandom(12)
            data = nonce + self.box.encrypt(nonce, data, path.name.encode())
        save_document(path, data, overwrite=True)

    def clear(self) -> None:
        for path in self.directory.glob("*.json"):
            path.unlink(missing_ok=True)
        (self.directory / "salt").unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            self.directory.rmdir()
