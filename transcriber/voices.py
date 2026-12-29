"""One explicitly authorized sample. The local browser owns the profile store."""

from contextlib import closing
from dataclasses import replace
from typing import Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import audio, diarize
from .config import Settings


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    consent: bool
    sound: audio.Sound = Field(default_factory=audio.Sound)
    start: float = Field(ge=0, le=86400)
    end: float = Field(gt=0, le=86400)
    channel: int | None = Field(default=None, ge=1, le=8)

    @model_validator(mode="after")
    def check_sample(self) -> Self:
        if not self.consent or not 2 <= self.end - self.start <= 12:
            raise ValueError("Нужны согласие и фрагмент от 2 до 12 секунд")
        if self.sound.channel == "separate" and not self.channel:
            raise ValueError("Укажите канал участника")
        return self


def _clip(settings: Settings, source: audio.Media, sample: Sample) -> np.ndarray:
    start, stop = round(sample.start * 16000), round(sample.end * 16000)
    sound = sample.sound
    if sample.channel:
        sound = sound.model_copy(update={"channel": "separate"})
    frames = []
    cursor = 0
    with closing(
        audio.stream(source, seconds=15, limit=settings.max_pcm_bytes, sound=sound)
    ) as reader:
        for block, _ in reader:
            if cursor + len(block) > start:
                chunk = block[max(0, start - cursor) : stop - cursor]
                if sample.channel:
                    if sample.channel > chunk.shape[1]:
                        raise ValueError("Нет канала")
                    frames.append(chunk[:, sample.channel - 1])
                else:
                    frames.append(chunk.mean(axis=1, dtype=np.float32))
            cursor += len(block)
            if cursor >= stop:
                break
    if not frames:
        raise ValueError("Нет фрагмента")
    wave = np.concatenate(frames)
    if len(wave) < 32000 or not np.isfinite(wave).all() or np.std(wave) < 0.001:
        raise ValueError("Слишком короткий или тихий фрагмент")
    return wave


def embedding(settings: Settings, source: audio.Media, sample: Sample) -> list[float]:
    if settings.private or not sample.consent:
        raise ValueError("Профили отключены")
    _, path = diarize.ensure_models(replace(settings, offline=True))
    wave = _clip(settings, source, sample)

    import sherpa_onnx

    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(str(path), num_threads=1)
    )
    stream = extractor.create_stream()
    stream.accept_waveform(16000, wave)
    stream.input_finished()
    if not extractor.is_ready(stream):
        raise ValueError("Недостаточно речи")
    vector = np.asarray(extractor.compute(stream))
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(norm) or norm < 1e-8:
        raise ValueError("Не удалось вычислить профиль")
    return (vector / norm).tolist()
