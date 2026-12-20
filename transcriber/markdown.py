"""Формирование Markdown-документа расшифровки."""

from __future__ import annotations

import datetime

from .paragraphs import Paragraph

_MODEL_LABELS = {
    "gigaam-v3-e2e-rnnt": "GigaAM v3 E2E RNN-T",
    "gigaam-v3-e2e-ctc": "GigaAM v3 E2E CTC",
    "gigaam-v3-ctc": "GigaAM v3 CTC",
    "gigaam-v3-rnnt": "GigaAM v3 RNN-T",
}

_VAD_LABELS = {
    "silero-vad": "Silero VAD",
    "gigaam-vad": "GigaAM VAD",
}

# символы Markdown, которые нужно экранировать в заголовке
_MARKDOWN_CHARS = str.maketrans(
    {"\\": "\\\\", "_": "\\_", "*": "\\*", "[": "\\[", "]": "\\]", "`": "\\`"}
)


def format_timestamp(seconds: float) -> str:
    """Формат «[ЧЧ:ММ:СС]»: секунды округляются вниз, часы могут превышать 99."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"[{hours:02d}:{minutes:02d}:{secs:02d}]"


def model_label(model_id: str, precision: str) -> str:
    """Человекочитаемое название модели с точностью (FP32/INT8)."""
    base = _MODEL_LABELS.get(model_id, model_id)
    return f"{base} ({precision.upper()})"


def vad_label(vad_id: str) -> str:
    """Человекочитаемое название детектора речи."""
    return _VAD_LABELS.get(vad_id, vad_id)


def speakers_header(num_speakers: int, shares: dict[int, float] | None = None) -> str:
    """Строка шапки «Говорящих: N» с долями времени при нескольких говорящих."""
    if num_speakers <= 1:
        return "- Говорящих: 1"
    parts = []
    for speaker in range(1, num_speakers + 1):
        share = int(shares.get(speaker, 0)) if shares else 0
        parts.append(f"Говорящий {speaker} — {share} % времени")
    return f"- Говорящих: {num_speakers} ({', '.join(parts)})"


def paragraph_text(paragraph: Paragraph, *, labels: bool) -> str:
    """Текст абзаца без Markdown: при labels — префикс «Говорящий N: »."""
    if labels and paragraph.speaker is not None:
        return f"Говорящий {paragraph.speaker}: {paragraph.text}"
    if labels:
        return f"Говорящий не определен: {paragraph.text}"
    return paragraph.text


def _paragraph_markdown(paragraph: Paragraph, *, labels: bool, timestamps: bool) -> str:
    """Строка абзаца для документа: метки «**Говорящий N:**» и время."""
    text = paragraph.text
    if labels and paragraph.speaker is not None:
        text = f"**Говорящий {paragraph.speaker}:** {text}"
    elif labels:
        text = f"**Говорящий не определен:** {text}"
    if timestamps:
        text = f"{format_timestamp(paragraph.start)} {text}"
    return text


def sanitize_title(title: str) -> str:
    """Убрать переводы строк, обрамляющие «#» и экранировать символы Markdown."""
    cleaned = " ".join(title.splitlines()).strip()
    cleaned = cleaned.strip("#").strip()
    return cleaned.translate(_MARKDOWN_CHARS)


def render_markdown(
    title: str,
    paragraphs: list[Paragraph],
    *,
    duration_s: float,
    model: str,
    vad: str,
    timestamps: bool = False,
    created_at: datetime.datetime | None = None,
    speakers: bool = False,
    num_speakers: int | None = None,
    speaker_shares: dict[int, float] | None = None,
) -> str:
    """Собрать документ: шапка с метаданными и абзацы расшифровки.

    При speakers и известном num_speakers в шапку добавляется строка
    «Говорящих: N», при нескольких говорящих абзацы получают метки
    «**Говорящий N:**».
    """
    created = created_at or datetime.datetime.now()
    lines = [
        f"# {sanitize_title(title)}",
        "",
        f"- Длительность: {format_timestamp(duration_s)}",
        f"- Модель: {model}",
        f"- Детекция речи: {vad_label(vad)}",
    ]
    if speakers and num_speakers is not None:
        lines.append(speakers_header(num_speakers, speaker_shares))
    lines.append(f"- Дата: {created.strftime('%Y-%m-%d')}")
    lines.append("")
    labels = bool(speakers and num_speakers is not None and num_speakers > 1)
    for para in paragraphs:
        lines.append(_paragraph_markdown(para, labels=labels, timestamps=timestamps))
        lines.append("")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n"
