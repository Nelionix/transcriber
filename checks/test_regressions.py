"""Offline regression checks. Inputs and model files exist only for the test."""

import hashlib
import os
import runpy
import subprocess
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from fastapi.testclient import TestClient

from transcriber import assistant, benchmark, catalog, diarize, watch
from transcriber.config import Settings
from transcriber.documents import Document
from transcriber.engine import Engine, EngineError
from transcriber.paragraphs import Word, word_text
from transcriber.sound import Sound
from transcriber.web import create_app

ROOT = Path(__file__).resolve().parents[1]


class RegressionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.settings = Settings(
            data_dir=self.root, models_dir=self.root, diarization_dir=self.root
        )

    def client(self, **options):
        app = create_app(replace(self.settings, **options), start_model_loading=False)
        return TestClient(app, base_url="http://localhost")

    def test_remote_model_rejected_before_sending_text(self):
        cfg = assistant.Connection(model="demo")
        for key in ("remote_host", "remote_model"):
            response = {"models": [{"name": "demo", key: "remote"}]}
            with patch.object(assistant, "_request", return_value=response) as request:
                with self.assertRaises(ValueError):
                    assistant.generate(
                        assistant.Query(connection=cfg, text="private"), self.root
                    )
                request.assert_called_once_with(cfg, "/api/tags")

    def test_private_settings(self):
        with self.client(private=True) as client:
            self.assertEqual(client.get("/api/ai/settings").status_code, 403)

    def test_watch_checks_content_and_keeps_edits(self):
        args = SimpleNamespace(
            folder=self.root,
            output=self.root / "out",
            profile="dictation",
            formats=["txt", "md"],
            obsidian=None,
            template="{stem}-{hash}",
            priority="oldest",
            interval=0,
            once=True,
            resume=True,
            restore_missing=False,
        )
        source = self.root / "voice.wav"
        source.write_bytes(b"old")
        document = SimpleNamespace(export=lambda fmt: source.read_bytes())

        def run():
            return watch.watch_folder(self.settings, args)

        with (
            patch.object(watch, "Transcriber") as service,
            patch.object(Document, "from_transcript", return_value=document),
        ):
            transcribe = service.return_value.transcribe
            with (
                self.assertLogs("transcriber", level="ERROR"),
                patch.object(watch, "save_document", side_effect=OSError("disk full")),
            ):
                self.assertEqual(run(), 1)
            self.assertTrue(transcribe.call_args.kwargs["defer_cleanup"])
            transcribe.return_value.finish_export.assert_not_called()
            self.assertEqual(run(), 0)
            transcribe.return_value.finish_export.assert_called_once()
            txt = next(args.output.glob("*.txt"))
            md = next(args.output.glob("*.md"))
            txt.unlink()
            md.write_bytes(b"edited")
            with self.assertLogs("transcriber", level="WARNING"):
                self.assertEqual(run(), 1)
            self.assertFalse(txt.exists())
            args.restore_missing = True
            self.assertEqual(run(), 0)
            self.assertEqual(txt.read_bytes(), b"old")
            self.assertEqual(md.read_bytes(), b"edited")
            st = source.stat()
            source.write_bytes(b"new")
            os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertEqual(run(), 0)
            self.assertEqual(
                {p.read_bytes() for p in args.output.glob("*.txt")}, {b"new", b"old"}
            )

    def test_tinyasr_does_not_inherit_gpu_or_gigaam_vad(self):
        for device in ("cuda", "directml", "cpu"):
            base = replace(self.settings, device=device, vad="gigaam-vad")
            tiny = catalog.runtime_settings(base, "tinyasr-ru", "int4")
            self.assertEqual((tiny.device, tiny.vad), ("cpu", "silero-vad"))
            giga = catalog.runtime_settings(base, "gigaam-v4-e2e-rnnt", "int8")
            self.assertEqual((giga.device, giga.vad), (device, "gigaam-vad"))

    def test_retest_preserves_second_track(self):
        audio = self.root / "tracks.m4a"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "anullsrc",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=550",
                "-t",
                "1",
                "-map",
                "0:a",
                "-map",
                "1:a",
                "-c:a",
                "aac",
                audio,
            ],
            check=True,
        )
        trial = benchmark.Trial(variants=["tinyasr-ru:int4"], sound=Sound(track=2))
        with patch.dict(os.environ), patch.object(benchmark, "Engine") as engine:
            benchmark._measure(self.settings, audio, trial)
            signal = engine.return_value.iter_segments.call_args.args[0]
            self.assertGreater(abs(signal).max(), 0.01)

    def test_tinyasr_word_boundaries(self):
        words = (Word(0, 1, "你好"), Word(1, 2, "世界", True))
        self.assertEqual(word_text(words), "你好世界")

    def test_export_accepts_job_speakers(self):
        cue = {"start": 0, "end": 1, "text": "Реплика", "speaker": None}
        result = {"title": "Интервью", "num_speakers": None, "paragraphs": [cue]}
        with self.client() as client:

            def export():
                return client.post("/api/export/txt", json=result)

            self.assertEqual(export().status_code, 200)
            result["num_speakers"] = 2
            cue["speaker"] = 1
            self.assertIn("Говорящий 1", export().content.decode())
            cue["speaker"] = False
            self.assertEqual(export().status_code, 400)
            self.assertIn("paragraphs.0.speaker", export().text)

    def test_repair_only_after_verification(self):
        seg = self.root / "segmentation.onnx"
        emb = self.root / "embedding.onnx"
        seg.write_bytes(b"good")
        digest = hashlib.sha256(b"good").hexdigest()
        with (
            patch.multiple(
                diarize, _SEGMENTATION_SHA256=digest, _EMBEDDING_SHA256=digest
            ),
            patch.object(diarize, "_download_to") as download,
            patch.object(diarize, "downloads_disabled", return_value=False),
            self.client() as client,
        ):

            def health():
                return client.get("/api/health").json()["speakers"]

            self.assertEqual(health()["missing"], [emb.name])
            emb.write_bytes(b"fail")
            self.assertEqual(health()["damaged"], [emb.name])
            self.assertFalse(health()["installed"])
            for mode in ("private", "offline"):
                with self.assertRaises(diarize.DiarizationError):
                    diarize.ensure_models(replace(self.settings, **{mode: True}))
            download.assert_not_called()
            download.side_effect = lambda url, path: path.write_bytes(b"broken")
            with self.assertRaises(diarize.DiarizationError):
                diarize.ensure_models(self.settings)
            self.assertEqual(emb.read_bytes(), b"fail")
            download.side_effect = lambda url, path: path.write_bytes(b"good")
            diarize.ensure_models(self.settings)
            self.assertTrue(health()["installed"])
            self.assertEqual(download.call_count, 2)

    def test_interrupted_sdk_download(self):
        with patch.dict(os.environ, TRANSCRIBER_SDK_CACHE=str(self.root)):
            download = runpy.run_path(str(ROOT / "platform/windows/build.py"))[
                "download"
            ]
        original = self.root / "source.zip"
        with ZipFile(original, "w") as archive:
            archive.writestr("a", "sample")
        cached = self.root / "cached.zip"
        cached.write_bytes(b"PK")
        with self.assertRaises(ValueError):
            download(cached.name, original.as_uri(), "invalid")
        self.assertEqual(cached.read_bytes(), b"PK")
        digest = hashlib.sha256(original.read_bytes()).hexdigest()
        with download(cached.name, original.as_uri(), digest) as repaired:
            self.assertEqual(repaired.read("a"), b"sample")

    def test_release_refuses_missing_keys(self):
        with patch.dict(
            os.environ,
            ANDROID_HOME=str(self.root),
            ANDROID_KEYSTORE="",
            ANDROID_CERT_SHA256="",
            WINDOWS_CERT_SHA1="",
        ):
            for platform, function, message in (
                ("android", "check_config", "ANDROID_KEYSTORE"),
                ("windows", "signing_identity", "WINDOWS_CERT_SHA1"),
            ):
                check = runpy.run_path(str(ROOT / "platform" / platform / "build.py"))[
                    function
                ]
                with patch.dict(check.__globals__, RELEASE=True):
                    with self.assertRaisesRegex(ValueError, message):
                        check()

    def test_windows_inventory_rejects_unlocked_package(self):
        inventory = runpy.run_path(str(ROOT / "platform/windows/build.py"))["inventory"]
        path = self.root / "sample.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(
                "extra.dist-info/METADATA", "Name: unexpected-package\nVersion: 1.0\n"
            )
        with (
            ZipFile(path) as archive,
            self.assertRaisesRegex(ValueError, "unexpected-package"),
        ):
            inventory(archive)

    def test_failed_warmup_discards_loaded_weights(self):
        engine = Engine(self.settings)

        def fail():
            engine._asr[("demo", "fp32")] = object()
            engine._vads["demo"] = object()
            raise EngineError("Missing detector")

        with patch.object(engine, "_load_default", side_effect=fail):
            with self.assertRaises(EngineError):
                engine.warm_up()
        self.assertFalse(engine.ready or engine.loading or engine._asr or engine._vads)
        with patch.object(engine, "_load_default"):
            engine.warm_up()
        self.assertTrue(engine.ready)

    def test_versions(self):
        version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))[
            "project"
        ]["version"]
        manifest = ElementTree.parse(
            ROOT / "platform/android/AndroidManifest.xml"
        ).getroot()
        ns = "{http://schemas.android.com/apk/res/android}"
        major, minor, patch_number = map(int, version.split("."))
        self.assertEqual(manifest.get(ns + "versionName"), version)
        self.assertEqual(
            int(manifest.get(ns + "versionCode")),
            major * 10000 + minor * 100 + patch_number,
        )
