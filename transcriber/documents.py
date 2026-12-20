"""Portable exports shared by CLI and the local editor."""

import html
import io
import re
import textwrap
import zipfile
from collections.abc import Iterator
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .markdown import format_timestamp
from .rules import dictionary, mask
from .service import Transcript

FORMATS = ("md", "txt", "json", "docx", "srt", "vtt")


class Cue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    start: float = Field(ge=0, le=1e7)
    end: float = Field(ge=0, le=1e7)
    speaker: str = Field(default="", max_length=100)
    text: str

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.start > self.end:
            raise ValueError("Конец раньше начала")
        return self

    def line(self, times: bool) -> str:
        prefix = format_timestamp(self.start) + " " if times else ""
        return prefix + (self.speaker + ": " if self.speaker else "") + self.text


class Document(BaseModel):
    title: str = Field(max_length=512)
    timestamps: bool = False
    paragraphs: list[Cue] = Field(max_length=100000)

    @classmethod
    def from_transcript(cls, result: Transcript) -> Self:
        labels = (result.num_speakers or 0) > 1
        paragraphs = []
        for p in result.paragraphs:
            name = f"Говорящий {p.speaker}" if p.speaker else "Говорящий не определён"
            paragraphs.append(
                Cue(start=p.start, end=p.end, text=p.text, speaker=name if labels else "")
            )
        return cls(title=result.title, timestamps=result.timestamps, paragraphs=paragraphs)

    def replace_terms(self, rules: str, redact: bool = False) -> None:
        apply = dictionary(rules)
        for p in self.paragraphs:
            p.text = apply(p.text)
            if redact:
                p.text = mask(p.text)
                p.speaker = ""
        if redact:
            self.title = "Обезличено"

    def export(self, fmt: str) -> str | bytes:
        if fmt == "json":
            return self.model_dump_json(indent=2) + "\n"
        if fmt in ("srt", "vtt"):
            return "\n\n".join(_subtitles(self.paragraphs, fmt == "vtt")) + "\n"
        lines = [p.line(self.timestamps) for p in self.paragraphs]
        if fmt == "docx":
            return _docx(self.title, lines)
        if fmt == "md":
            lines.insert(0, "# " + self.title)
        elif fmt != "txt":
            raise ValueError("Неизвестный формат")
        return "\n\n".join(lines) + "\n"


class Replacement(BaseModel):
    document: Document
    rules: str = Field(max_length=16000)
    redact: bool = False


def _time(ms: int, vtt: bool) -> str:
    seconds, fraction = divmod(ms, 1000)
    return format_timestamp(seconds)[1:-1] + ("." if vtt else ",") + f"{fraction:03}"


def _subtitles(paragraphs: list[Cue], vtt: bool) -> Iterator[str]:
    """Split long edited paragraphs proportionally, preserving paragraph bounds."""
    if vtt:
        yield "WEBVTT"
    index = 0
    for p in sorted(paragraphs, key=lambda x: x.start):
        if not p.text.strip():
            continue
        lines = textwrap.wrap(" ".join(p.line(False).split()), width=42)
        blocks = ["\n".join(lines[i : i + 2]) for i in range(0, len(lines), 2)]
        start = round(p.start * 1000)
        duration = max(len(blocks), round(p.end * 1000) - start)
        for i, block in enumerate(blocks):
            index += 1
            left = _time(start + i * duration // len(blocks), vtt)
            right = _time(start + (i + 1) * duration // len(blocks), vtt)
            text = html.escape(block, quote=False)
            yield ("" if vtt else f"{index}\n") + f"{left} --> {right}\n{text}"


def _docx(title: str, lines: list[str]) -> bytes:
    def paragraph(text: str, heading: bool) -> str:
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text)
        runs = "<w:br/>".join(
            f'<w:t xml:space="preserve">{html.escape(part)}</w:t>' for part in cleaned.splitlines()
        )
        style = '<w:rPr><w:b/><w:sz w:val="32"/></w:rPr>' if heading else ""
        return f"<w:p><w:r>{style}{runs}</w:r></w:p>"

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as doc:
        doc.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/><Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.document.main+xml"/></Types>',
        )
        doc.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        )
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body>"
            + paragraph(title, True)
            + "".join(paragraph(line, False) for line in lines)
            + "<w:sectPr/></w:body></w:document>",
        )
    return output.getvalue()
