"""Streaming multipart reader. Keep one audio buffer, bound metadata separately."""

from __future__ import annotations

import asyncio
import email.parser
import email.policy
import io
import pathlib
import tempfile
from contextlib import ExitStack
from typing import Any, BinaryIO

from fastapi import Request
from python_multipart import MultipartParser
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header

from .audio import Media
from .config import limit_text

OVERHEAD = 64 * 1024


class TooLarge(ValueError):
    pass


class Form:
    def __init__(self, limit: int, stream: BinaryIO | None = None):
        self.limit = limit
        self.fields: dict[str, str] = {}
        self.filename: str | None = None
        self.audio: BinaryIO = stream or io.BytesIO()
        self.done = False
        self.parts = 0
        self.in_value = False

    def begin(self) -> None:
        self.parts += 1
        if self.parts > 16:
            raise ValueError
        self.header = bytearray()
        self.field = bytearray()
        self.name = ""
        self.is_file = False

    def append_header(self, data: bytes, start: int, end: int) -> None:
        if len(self.header) + end - start > 8192:
            raise ValueError
        self.header.extend(data[start:end])

    def header_value(self, data: bytes, start: int, end: int) -> None:
        if not self.in_value:
            self.header.extend(b": ")
            self.in_value = True
        self.append_header(data, start, end)

    def header_begin(self) -> None:
        self.in_value = False

    def header_end(self) -> None:
        self.header.extend(b"\r\n")
        if len(self.header) > 8192:
            raise ValueError

    def headers_finished(self) -> None:
        # Only the small MIME headers need RFC 5987 filename decoding.
        header = email.parser.BytesHeaderParser(policy=email.policy.default).parsebytes(
            bytes(self.header) + b"\r\n"
        )
        self.name = str(header.get_param("name", header="content-disposition") or "")
        if not self.name or self.name in self.fields:
            raise ValueError
        if self.name == "file":
            filename = header.get_filename()
            if self.filename is not None or not filename:
                raise ValueError
            self.filename = filename
            self.is_file = True

    def data(self, data: bytes, start: int, end: int) -> None:
        if self.is_file:
            if self.audio.tell() + end - start > self.limit:
                raise TooLarge(f"Файл больше {limit_text(self.limit)}")
            self.audio.write(memoryview(data)[start:end])
        else:
            if len(self.field) + end - start > (60000 if self.name == "trial" else 4096):
                raise ValueError
            self.field.extend(data[start:end])

    def part_end(self) -> None:
        if not self.is_file:
            self.fields[self.name] = self.field.decode("utf-8")

    def end(self) -> None:
        self.done = True


async def read_upload(
    request: Request, limit: int, resources: ExitStack
) -> tuple[dict[str, str], str, Media]:
    cap = limit + OVERHEAD
    length = int(request.headers.get("content-length", "0"))
    if length > cap:
        raise TooLarge(f"Файл больше {limit_text(limit)}")
    mime, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary", b"")
    if length < 0 or mime != b"multipart/form-data" or not 1 <= len(boundary) <= 70:
        raise ValueError
    path = None
    sink: BinaryIO
    if not length or length > 16 * 1024**2:
        folder = resources.enter_context(tempfile.TemporaryDirectory(prefix="transcriber-"))
        path = pathlib.Path(folder) / "audio"
        sink = resources.enter_context(path.open("xb"))
    else:
        sink = io.BytesIO()
    form = Form(limit, sink)
    callbacks: Any = {
        "on_part_begin": form.begin,
        "on_header_begin": form.header_begin,
        "on_header_field": form.append_header,
        "on_header_value": form.header_value,
        "on_header_end": form.header_end,
        "on_headers_finished": form.headers_finished,
        "on_part_data": form.data,
        "on_part_end": form.part_end,
        "on_end": form.end,
    }
    parser = MultipartParser(boundary, callbacks)
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cap:
            raise TooLarge(f"Файл больше {limit_text(limit)}")
        try:
            if chunk:
                if len(chunk) >= 65536:
                    await asyncio.to_thread(parser.write, chunk)
                else:
                    parser.write(chunk)
        except MultipartParseError as exc:
            raise ValueError from exc
    parser.finalize()
    if not form.done:
        raise ValueError
    if isinstance(sink, io.BytesIO):
        return form.fields, form.filename or "", sink.getvalue()
    sink.close()
    assert path is not None
    return form.fields, form.filename or "", path
