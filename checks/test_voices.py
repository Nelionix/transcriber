"""Consent, isolation and timing of local speaker samples."""

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from transcriber import diarize, voices
from transcriber.config import Settings
from transcriber.diarize import SpeakerTurn as Turn
from transcriber.recovery import Block
from transcriber.web import create_app


class VoiceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.settings = Settings(data_dir=root, models_dir=root, diarization_dir=root)

    def test_overlap_union_and_old_checkpoints(self):
        turns = [
            Turn(0, 4, 1),
            Turn(1, 5, 1),
            Turn(2, 4, 2),
            Turn(3, 5, 3),
            Turn(6, 8, 1),
            Turn(6, 6.1, 2),
            Turn(7.8, 9, 3),
        ]
        self.assertEqual(diarize.overlap_intervals(reversed(turns)), [(2, 5), (7.8, 8)])
        old = Block.model_validate({"segments": [], "count": 2, "note": None})
        self.assertEqual(old.overlaps, ())

    def test_sample_across_blocks_and_channel(self):
        tone = np.tile([0.1, -0.1], 16000).astype("float32")
        left = np.column_stack((tone, tone * 0))
        sample = voices.Sample(start=1, end=3, channel=1, consent=True)
        for channel in (1, 2, 3):
            blocks = ((pcm, 4.0) for pcm in (left, -left))
            with patch.object(voices.audio, "stream", return_value=blocks):
                part = sample.model_copy(update={"channel": channel})
                if channel == 1:
                    wave = voices._clip(self.settings, b"file", part)
                    np.testing.assert_array_equal(wave[:16000], tone[16000:])
                    np.testing.assert_array_equal(wave[16000:], -tone[:16000])
                else:
                    with self.assertRaises(ValueError):
                        voices._clip(self.settings, b"file", part)

    def test_consent_required_and_never_fetch_weights(self):
        app = create_app(self.settings, start_model_loading=False)
        with TestClient(app, base_url="http://localhost") as client:

            def post(**fields):
                sample = {"start": 0, "end": 5, **fields}
                return client.post(
                    "/api/voice-sample",
                    files={"file": ("file", b"test")},
                    data={"sample": json.dumps(sample)},
                )

            with patch.object(voices, "embedding", return_value=[1.0]) as extract:
                for value in (False, None, "true", 1):
                    self.assertEqual(post(consent=value).status_code, 400)
                self.assertEqual(post().status_code, 400)
                self.assertEqual(post(consent=True, end=13).status_code, 400)
                self.assertEqual(post(consent=True, end=1).status_code, 400)
                extract.assert_not_called()
                response = post(consent=True)
                self.assertEqual(response.json(), {"vector": [1.0]})
                self.assertEqual(response.headers["cache-control"], "no-store")
            with patch.object(
                diarize,
                "ensure_models",
                side_effect=diarize.DiarizationError("private path"),
            ) as load:
                response = post(consent=True)
                self.assertEqual(response.status_code, 409)
                self.assertNotIn("private path", response.text)
                self.assertTrue(load.call_args.args[0].offline)

    def test_reject_private_and_network_modes_before_upload(self):
        app = create_app(
            replace(self.settings, private=True), start_model_loading=False
        )
        with TestClient(app, base_url="http://localhost") as client:
            self.assertEqual(client.post("/api/voice-sample").status_code, 403)
        with patch.dict(
            os.environ,
            TRANSCRIBER_PUBLIC_ORIGIN="https://test.invalid",
            TRANSCRIBER_PASSWORD="local",
        ):
            app = create_app(self.settings, start_model_loading=False)
        with TestClient(app, base_url="https://test.invalid") as client:
            client.auth = ("transcriber", "local")
            self.assertIn('data-remote="1"', client.get("/").text)
            self.assertEqual(client.post("/api/voice-sample").status_code, 403)
