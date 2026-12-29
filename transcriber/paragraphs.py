"""Группировка сегментов распознавания в абзацы."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable


@dataclasses.dataclass(frozen=True, slots=True)
class Word:
    start: float
    end: float
    text: str
    join: bool = False
    confidence: float | None = None


def word_text(words: tuple[Word, ...]) -> str:
    return "".join(("" if not i or word.join else " ") + word.text for i, word in enumerate(words))


@dataclasses.dataclass(frozen=True, slots=True)
class Segment:
    """Фрагмент речи с границами в секундах; speaker — номер с 1 или None."""

    start: float
    end: float
    text: str
    speaker: int | None = None
    words: tuple[Word, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Paragraph:
    """Абзац из нескольких сегментов; speaker — говорящий первого сегмента."""

    start: float
    end: float
    text: str
    speaker: int | None = None
    words: tuple[Word, ...] = ()


def group_paragraphs(
    segments: Iterable[Segment],
    *,
    pause_s: float = 2.0,
    max_s: float = 40.0,
    split_on_speaker: bool = False,
) -> list[Paragraph]:
    """Собрать сегменты в абзацы.

    Новый абзац начинается, если пауза после предыдущего сегмента >= pause_s,
    если добавление сегмента растянет абзац дольше max_s (при наличии уже
    хотя бы одного сегмента) или — при split_on_speaker=True — если сменился
    говорящий. Вход может быть неотсортированным.
    """
    usable = []
    for seg in segments:
        # Сегменты с невыполнимыми временами (NaN/inf, отрицательные)
        # выбрасываем, у перевернутых (end < start) сжимаем конец к началу.
        # Пустой текст выбрасывается, кроме частей отрезков разделения
        # говорящих (speaker задан): они хранят границы для смены абзацев.
        if seg.speaker is None and (not seg.text or not seg.text.strip()):
            continue
        if not math.isfinite(seg.start) or not math.isfinite(seg.end):
            continue
        if seg.start < 0:
            continue
        if seg.end < seg.start:
            seg = dataclasses.replace(seg, end=seg.start)
        usable.append(seg)
    ordered = sorted(usable, key=lambda s: s.start)
    paragraphs: list[Paragraph] = []
    opened = False
    current_start = 0.0
    current_end = 0.0
    current_speaker: int | None = None
    parts: list[str] = []
    words: list[Word] = []
    for seg in ordered:
        if opened:
            gap = seg.start - current_end
            too_long = seg.end - current_start > max_s
            speaker_changed = split_on_speaker and seg.speaker != current_speaker
            if gap >= pause_s or too_long or speaker_changed:
                if parts:
                    paragraphs.append(
                        Paragraph(
                            start=current_start,
                            end=current_end,
                            text=" ".join(" ".join(parts).split()),
                            speaker=current_speaker,
                            words=tuple(words),
                        )
                    )
                parts = []
                words = []
                opened = False
        if not opened:
            opened = True
            current_start = seg.start
            current_speaker = seg.speaker
            current_end = seg.end
        current_end = max(current_end, seg.end)
        if seg.text:
            if parts and seg.words and seg.words[0].join:
                parts[-1] += seg.text
            else:
                parts.append(seg.text)
            words.extend(seg.words)
    if parts:
        paragraphs.append(
            Paragraph(
                start=current_start,
                end=current_end,
                text=" ".join(" ".join(parts).split()),
                speaker=current_speaker,
                words=tuple(words),
            )
        )
    return paragraphs
