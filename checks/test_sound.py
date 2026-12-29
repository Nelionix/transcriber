import base64
import io
import json
import unittest
import wave

import numpy as np

from transcriber import audio
from transcriber.sound import Levels, Sound


def stereo(seconds=1):
    time = np.arange(16000 * seconds) / 16000
    return (np.sin(time * 440 * 2 * np.pi) * 0.1).astype("float32")


def wav(pcm):
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(2)
        file.setsampwidth(2)
        file.setframerate(16000)
        file.writeframes(np.rint(pcm * 32767).astype("<i2").tobytes())
    return output.getvalue()


class AudioTests(unittest.TestCase):
    def test_analysis_continues_after_preview(self):
        signal = stereo(17)
        signal[: 16 * 16000] = 0
        data = wav(np.column_stack((signal * 0, signal)))
        preview = audio.diagnose(data, Sound(), False)
        self.assertEqual(preview["checked_s"], 15)
        self.assertEqual(preview["peak_db"], -120)
        settings = Sound(profile="auto", channel="auto", noise=False)
        full = audio.diagnose(data, settings, False, listen=True)
        self.assertEqual(full["checked_s"], 17)
        self.assertEqual(full["channel"], "right")
        self.assertTrue(full["full"])
        self.assertNotIn("noise", full["effects"])
        self.assertGreater(full["peak_db"], -22)
        with wave.open(io.BytesIO(base64.b64decode(full["after"]))) as sample:
            self.assertEqual(sample.getnchannels(), 1)
        json.dumps(full, allow_nan=False)

    def test_antiphase_survives_mono_conversion(self):
        signal = stereo()
        data = wav(np.column_stack((signal, -signal)))
        blocks = list(
            audio.stream(data, seconds=15, limit=1920000, sound=Sound(channel="auto"))
        )
        self.assertEqual(blocks[0][0].shape[1], 1)
        self.assertGreater(abs(blocks[0][0]).max(), 0.08)

    def test_independent_speakers_and_damaged_channel(self):
        signal = stereo()
        levels = Levels(2)
        levels.add(np.column_stack((signal, np.roll(signal, 40) * 0.03)))
        self.assertEqual(levels.result(16000, True)["suggested_channel"], "both")
        levels.add(np.column_stack((signal, np.full_like(signal, np.nan))))
        self.assertEqual(levels.result(16000, True)["suggested_channel"], "left")

    def test_clipped_copy_and_noise_strength(self):
        signal = stereo()
        levels = Levels(2)
        levels.add(np.column_stack((np.clip(16 * signal, -1, 1), signal)))
        result = levels.result(16000, True)
        self.assertEqual(result["suggested_channel"], "right")
        self.assertGreater(result["channels"][0]["clipped_pct"], 10)
        self.assertIn(
            "nr=14", Sound().filters("street", result["reduction_db"])["noise"]
        )
