import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from transcriber import diagnostics
from transcriber.config import Settings
from transcriber.web import create_app


class DiagnosticsTests(unittest.TestCase):
    def test_runtime_corruption(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = {}
            for name in ("desktop.py", "python.exe", "ffmpeg.exe"):
                (root / name).write_bytes(b"test")
                index[name] = hashlib.sha256(b"test").hexdigest()
            (root / "integrity.json").write_text(json.dumps(index))
            self.assertEqual(diagnostics._runtime(root), "ok")
            (root / "desktop.py").write_bytes(b"edit")
            self.assertEqual(diagnostics._runtime(root), "invalid")

    def test_private_report_never_calls_download_or_logs_personal_data(self):
        with tempfile.TemporaryDirectory() as folder:
            secret = Path(folder) / "personal-file"
            settings = Settings(
                private=True,
                models_dir=secret,
                data_dir=secret,
                diarization_dir=secret,
                recovery_password="never-export",
            )
            app = create_app(settings, start_model_loading=False)
            with (
                TestClient(app, base_url="http://localhost") as client,
                patch("urllib.request.urlopen", side_effect=AssertionError),
                patch.object(diagnostics, "_tool", return_value="ok"),
            ):
                response = client.post("/api/doctor", json={})
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertEqual(
                set(result), {"version", "system", "python", "checks", "ok"}
            )
            self.assertEqual(result["checks"]["weights"], "missing_or_invalid")
            self.assertNotIn("personal-file", response.text)
            self.assertNotIn("never-export", response.text)
            self.assertNotIn(settings.model, response.text)
            self.assertFalse(secret.exists())
