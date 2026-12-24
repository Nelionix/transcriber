"""Opt-in, per-recording ASR checkpoints. Never store audio or deserialize executable data."""

import contextlib
import hashlib
from pathlib import Path

from pydantic import BaseModel

from .audio import Media
from .paragraphs import Segment
from .storage import save_document


class Block(BaseModel):
    segments: list[Segment]
    count: int | None
    note: str | None


class Journal:
    def __init__(self, root: Path, source: Media, options: tuple[object, ...]):
        if isinstance(source, bytes):
            digest = hashlib.sha256(source)
        else:
            with source.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256")
        digest.update(repr(options).encode())
        self.directory = root / ".resume" / digest.hexdigest()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def read(self, start: int, checksum: str) -> Block | None:
        path = self.directory / f"{start}-{checksum}.json"
        try:
            return Block.model_validate_json(path.read_bytes())
        except (ValueError, FileNotFoundError):
            return None

    def write(self, start: int, checksum: str, block: Block) -> None:
        save_document(
            self.directory / f"{start}-{checksum}.json", block.model_dump_json(), overwrite=True
        )

    def clear(self) -> None:
        for path in self.directory.glob("*.json"):
            path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            self.directory.rmdir()
