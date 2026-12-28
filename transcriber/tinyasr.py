"""TinyASR v10, offline file API. The WASM guest imports only a monotonic clock."""

from __future__ import annotations

import gzip
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import wasmtime as wasm

from .catalog import Model
from .paragraphs import Segment, Word


class TinyASR:
    def __init__(self, path: Path, entry: Model, vad: Path) -> None:
        self.store = wasm.Store()
        self.store.set_limits(memory_size=512 << 20)
        module = wasm.Module.from_file(self.store.engine, str(path / "tinyasr.wasm"))
        clock = wasm.Func(self.store, wasm.FuncType([], [wasm.ValType.f64()]), time.monotonic)
        self.api = wasm.Instance(self.store, module, [clock]).exports(self.store)
        memory = self.api["memory"]
        if not isinstance(memory, wasm.Memory):
            raise TypeError("Нет памяти WebAssembly для TinyASR")
        self.memory = memory
        if self._call("version") != 10:
            raise ValueError("Несовместимая версия TinyASR")
        self.language = entry.language.encode() + b"\0"
        with gzip.open(path / entry.pack) as stream:
            weights = stream.read()
        detector = vad.read_bytes()
        with self._buffer(weights) as model, self._buffer(detector) as silero:
            self.handle = self._create("load", model, len(weights), silero, len(detector))

    def _call(self, name: str, *args: int) -> Any:
        function = self.api["tinyasr_" + name]
        if not isinstance(function, wasm.Func):
            raise TypeError(f"TinyASR не поддерживает {name}")
        return function(self.store, *args)

    @contextmanager
    def _buffer(self, data: bytes) -> Iterator[int]:
        ptr = self._call("alloc", len(data))
        if not ptr:
            raise MemoryError("Недостаточно памяти для TinyASR")
        try:
            self.memory.write(self.store, data, ptr)
            yield ptr
        finally:
            self._call("dealloc", ptr, len(data))

    def _string(self, ptr: int) -> str:
        # Only read inside linear memory and cap the size of one sentence.
        data = bytearray()
        for offset in range(ptr, ptr + 1024**2, 1024):
            chunk = self.memory.read(self.store, offset, offset + 1024)
            part, end, _ = chunk.partition(b"\0")
            data.extend(part)
            if end:
                return data.decode()
            if not chunk:
                break
        raise ValueError("Некорректный ответ TinyASR")

    def _create(self, name: str, *args: int) -> int:
        with self._buffer(bytes(512)) as error:
            ptr = self._call(name, *args, error, 512)
            if not ptr:
                raise ValueError(self._string(error) or "Ошибка TinyASR")
            return int(ptr)

    def recognize(self, waveform: np.ndarray) -> str:
        return " ".join(seg.text for seg in self.segments(waveform, 16000))

    def segments(self, waveform: np.ndarray, sample_rate: int) -> Iterator[Segment]:
        if sample_rate != 16000 or waveform.ndim != 1:
            raise ValueError("TinyASR ожидает моно 16 кГц")
        with self._buffer(self.language) as lang:
            file = self._create("file_new", self.handle, lang, 4)
        try:
            step = 10 * sample_rate
            for start in range(0, waveform.size, step):
                block = waveform[start : start + step].astype("<f4", copy=False)
                with self._buffer(block.tobytes()) as ptr:
                    self._call("file_push", file, ptr, block.size)
                yield from self._drain(file)
            self._call("file_finish", file)
            yield from self._drain(file)
        finally:
            self._call("file_free", file)

    def _drain(self, file: int) -> Iterator[Segment]:
        while ptr := self._call("file_next", file):
            words: list[Word] = []
            text = ""
            for item in json.loads(self._string(ptr)):
                word = Word(item["start"], item["end"], item["text"], bool(item.get("join")))
                if text and not item.get("join"):
                    text += " "
                text += word.text
                words.append(word)
            if words:
                yield Segment(words[0].start, words[-1].end, text, words=tuple(words))
