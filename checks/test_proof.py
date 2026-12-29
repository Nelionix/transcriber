import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from transcriber.benchmark import Trial, _measure
from transcriber.config import Settings
from transcriber.engine import _timed_words
from transcriber.paragraphs import Segment


class ProofTests(unittest.TestCase):
    def test_confidence_requires_aligned_scores(self):
        raw = SimpleNamespace(
            tokens=["про", "ба", " два"],
            timestamps=[0, 0.1, 0.2],
            start=0,
            end=2,
            text="проба два",
            logprobs=[-2, -2, 0],
        )
        first, second = _timed_words(raw)
        self.assertAlmostEqual(first.confidence, 0.1353)
        self.assertEqual(second.confidence, 1)
        for invalid in [None, [-1], [float("nan"), -1, 0]]:
            raw.logprobs = invalid
            self.assertIsNone(_timed_words(raw)[0].confidence)

    def test_recheck_only_selected_clips(self):
        pcm = np.column_stack((np.ones(48000), np.zeros(48000)))
        trial = Trial(
            variants=["test"],
            passages=[
                {"start": 0.25, "end": 0.75, "channel": 1},
                {"start": 2, "end": 3, "channel": 2},
            ],
        )
        with (
            patch.dict(os.environ),
            patch("transcriber.benchmark.Engine") as engine,
            patch("transcriber.audio.stream", return_value=[(pcm, 3)]) as reader,
        ):
            recognize = engine.return_value.iter_segments
            recognize.return_value = [Segment(0, 0.4, "test")]
            row = _measure(Settings(), b"", trial)
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(recognize.call_count, 2)
            a, b = [call.args[0] for call in recognize.call_args_list]
            self.assertEqual((len(a), len(b)), (8000, 16000))
            self.assertTrue(a.all() and not b.any())
            self.assertEqual(
                [(w["passage"], w["start"]) for w in row["units"]], [(0, 0.25), (1, 2)]
            )
