"""Exercise the actual WebUI in two tabs, without weights or user profiles."""

import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from playwright.sync_api import sync_playwright

from transcriber.config import Settings
from transcriber.web import create_app


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        root = Path(folder.name)
        cfg = Settings(
            offline=True, data_dir=root, models_dir=root, diarization_dir=root
        )
        engine = SimpleNamespace(ready=True, loading=False)
        app = create_app(cfg, engine=engine, start_model_loading=False)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        cls.addClassCleanup(listener.close)
        cls.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()
        cls.addClassCleanup(thread.join, 10)
        cls.addClassCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Could not start test server")
            time.sleep(0.05)
        runtime = sync_playwright().start()
        cls.addClassCleanup(runtime.stop)
        chrome = (
            os.getenv("CHROMIUM")
            or shutil.which("chromium")
            or shutil.which("google-chrome")
        )
        cls.browser = runtime.chromium.launch(executable_path=chrome)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.errors = []

    def tab(self):
        page = self.context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(self.url)
        page.wait_for_selector(".health.ready")
        return page

    def show(self, page, words=None):
        page.evaluate(
            """words => {
            const text = words ? words.map(w => w.text).join("") : "Original";
            state.jobId = "test";
            showResult({title:"Example", model:"TinyASR", text, elapsed_s:1, duration_s:5,
              paragraphs:[{start:0,end:5,text,words:words || []}], markdown:text});
        }""",
            words,
        )

    def test_adjacent_words(self):
        page = self.tab()
        self.show(
            page,
            [
                {"text": "你好", "start": 0, "end": 2},
                {"text": "世界", "start": 2, "end": 5},
            ],
        )
        self.assertEqual(page.locator("#result-text .word").count(), 2)
        self.assertFalse(self.errors)

    def test_plain_library(self):
        self.check_tabs(encrypted=False)

    def test_encrypted_library(self):
        self.check_tabs(encrypted=True)

    def wait(self, page, condition):
        # wait_for_function uses eval, which the app's Content Security Policy forbids.
        deadline = time.monotonic() + 30
        while not page.evaluate(condition):
            if time.monotonic() > deadline:
                self.fail(f"Timed out waiting for {condition}")
            page.wait_for_timeout(100)

    def check_tabs(self, encrypted):
        def history(page):
            page.click("nav [data-view=history]")
            page.wait_for_selector("#library .library-row")

        def unlock(page):
            page.evaluate("ui.vault.open=true")
            page.fill("#master", "local-test-library")
            page.click("#unlock")
            self.wait(page, "!!masterKey")

        def edit(page, value):
            page.locator("#result-text textarea").first.fill(value)
            self.wait(page, "state.dirty === false")

        def stored():
            return editor.evaluate("""async () => {
                const doc = (await library("getAll"))[0]?.doc;
                return [doc?.paragraphs[0].text, doc?.favorite];
            }""")

        editor = self.tab()
        self.show(editor)
        editor.click("#keep")
        editor.wait_for_selector("#keep:disabled")
        if encrypted:
            history(editor)
            unlock(editor)
            editor.click("nav [data-view=studio]")
        other = self.tab()
        other.click("nav [data-view=history]")
        if encrypted:
            unlock(other)
        row = "#library .library-row"
        other.wait_for_selector(row)
        editor.click("#inline-edit")
        edit(editor, "New")
        other.click(row + " button[aria-pressed]")
        other.wait_for_selector(row + " button[aria-pressed=true]")
        self.assertEqual(stored(), ["New", True])
        other.click(row + " button:nth-child(2)")
        other.click("#inline-edit")
        edit(editor, "Current")
        other.locator("#result-text textarea").first.fill("Stale")
        self.wait(other, "!state.result.stored && state.dirty")
        self.assertEqual(stored()[0], "Current")
        history(other)
        other.click(row + " button:last-child")
        self.wait(editor, "!state.result.stored")
        editor.locator("#result-text textarea").first.fill("Local")
        self.wait(editor, "state.dirty")
        self.assertIsNone(stored()[0])
        self.assertFalse(self.errors)

    def test_proofreading_and_dictionary(self):
        page = self.tab()
        self.show(page, [{"text": "тест", "start": 0, "end": 2, "confidence": 0.2}])
        self.assertEqual(page.locator("#result-text .low-score").count(), 1)
        page.click("#inline-edit")
        page.locator("#result-text textarea").first.fill("термин")
        page.evaluate("ui.lexicon.open=true")
        page.click("#learn-rules")
        page.click("#learned-rules button")
        self.assertEqual(page.input_value("#dictionary"), "тест => термин")
        self.assertIsNone(
            page.evaluate('localStorage.getItem("transcriber.dictionary")')
        )
        self.assertEqual(
            page.evaluate('formatNumbers("сто рублей пять копеек")'), "100,05 ₽"
        )
        self.assertEqual(
            page.evaluate('formatNumbers("двадцать пятого мая")'), "25 мая"
        )
        self.assertEqual(page.evaluate('formatNumbers("семь юаней")'), "7 ¥")
        page.evaluate("""() => {
            for(let i=0; i<35; i++) {
                setCueText(cues()[0], "edit "+i);
                documentChanged();
            }
            restoreRevision(0, true);
        }""")
        self.assertEqual(page.evaluate("cues()[0].text"), "тест")
        self.assertFalse(self.errors)

    def test_voice_profiles(self):
        page = self.tab()
        calls = []

        def sample(route):
            calls.append(route.request.post_data_buffer)
            route.fulfill(json={"vector": [1] + [0] * 191})

        page.route("**/api/voice-sample", sample)
        page.evaluate("""() => {
            ui.master.value = "local-test-library";
            return openVault(null);
        }""")
        self.assertTrue(page.evaluate("!!masterKey"))
        page.evaluate("""() => {
            state.jobId = "test";
            state.file = new File(["sample"], "secret.wav");
            showResult({title:"Example", model:"Demo", text:"one two", markdown:"one two",
              elapsed_s:1, duration_s:9, num_speakers:2, overlaps:[[4,5]],
              paragraphs:[{start:0,end:5,text:"one",speaker:1,words:[]},
                          {start:4,end:9,text:"two",speaker:2,words:[]}]});
            ui.conversation.open = ui["voice-profiles"].open = true;
        }""")
        self.wait(page, 'ui["profile-clip"].options.length===1')
        self.assertIsNone(page.evaluate("""
            suggestVoice([{name:"a",vector:[1,0]},{name:"b",vector:[1,0]}],[1,0])
        """))
        self.assertIsNone(page.evaluate('suggestVoice([{name:"a",vector:[1,0]}],[0,1])'))
        self.assertIn("перебивания от 0,2 с — 1", page.inner_text("#talk-stats"))
        self.assertIn("1,0 с", page.inner_text("#talk-stats"))
        self.assertIn("00:00:04", page.inner_text("#profile-clip"))
        page.fill("#profile-name", "Local name")
        self.assertTrue(page.is_disabled("#save-voice"))
        self.assertFalse(calls)
        page.check("#voice-consent")
        page.click("#save-voice")
        self.wait(page, 'ui["profile-status"].textContent.includes("сохранён")')
        self.assertFalse(page.is_checked("#voice-consent"))
        self.assertEqual(len(calls), 1)
        self.assertNotIn(b"secret.wav", calls[0])
        self.assertNotIn(b"Local name", calls[0])
        self.assertIn(b'"consent":true', calls[0])
        self.assertIn(b'"end":4', calls[0])
        self.assertNotIn("Local name", page.evaluate('rawStore("getAll").then(JSON.stringify)'))
        self.assertEqual(page.evaluate('library("getAll")'), [])
        with page.expect_download() as download:
            page.evaluate("ui.backup.click()")
        self.assertNotIn(":voice-profiles:", download.value.path().read_text())
        page.select_option("#profile-speaker", "2")
        page.check("#voice-consent")
        page.click("#match-voice")
        page.wait_for_selector("#apply-voice")
        self.assertEqual(page.evaluate("state.result.names"), {})
        page.click("#apply-voice")
        self.assertEqual(page.evaluate("state.result.names[2]"), "Local name")
        self.assertNotIn("vector", page.evaluate("JSON.stringify(state.result)"))
        page.evaluate("restoreRevision(0,true)")
        self.assertEqual(page.evaluate("state.result.names"), {})
        page.evaluate("listProfiles()")
        self.assertIn("Local name", page.text_content("#saved-voices"))
        page.evaluate("lockLibrary()")
        self.assertEqual(page.text_content("#saved-voices"), "")
        page.evaluate("""async () => {
            ui.master.value = "local-test-library";
            await openVault(null);
            await listProfiles();
            ui["saved-voices"].firstChild.click();
        }""")
        self.wait(page, 'ui["saved-voices"].textContent.includes("Нет сохранённых")')
        self.assertIsNone(page.evaluate('rawStore("get",voiceId)'))
        self.assertFalse(self.errors)
