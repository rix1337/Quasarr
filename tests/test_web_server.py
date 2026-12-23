import json
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from wsgiref.util import setup_testing_defaults

from bottle import Bottle, request

from quasarr.i18n import LANGUAGES
from quasarr.providers.web_server import Server, finish_setup_step


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()

    def call(self, path, method="GET"):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO=path, REQUEST_METHOD=method)
        response = []
        body = self.server(env, lambda status, headers, *args: response.append(status))
        try:
            return response[0].split()[0], b"".join(body)
        finally:
            if hasattr(body, "close"):
                body.close()

    def test_setup_completion_only_releases_its_own_stage(self):
        first = Bottle()
        second = Bottle()
        old = Event()
        current = Event()
        self.server.routes = (first, old, True)

        @first.post("/complete")
        def complete():
            self.assertTrue(request.environ["quasarr.setup"])
            self.server.routes = (second, current, False)
            finish_setup_step()
            return "finished"

        @second.get("/complete")
        def main():
            self.assertFalse(request.environ["quasarr.setup"])
            return "main"

        self.assertEqual(self.call("/complete", "POST"), ("200", b"finished"))
        self.assertFalse(current.is_set())
        self.assertEqual(self.call("/complete"), ("200", b"main"))

    def test_concurrent_setup_posts_cannot_save_twice(self):
        stage = Bottle()
        self.server.routes = (stage, Event(), True)
        entered, release = Event(), Event()
        saved = []

        @stage.post("/save")
        def save():
            saved.append("submitted")
            entered.set()
            release.wait(3)
            finish_setup_step()
            return "ok"

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.call, "/save", "POST")
            self.assertTrue(entered.wait(2))
            second = pool.submit(self.call, "/save", "POST")
            release.set()
            self.assertEqual(first.result()[0], "200")
            self.assertEqual(second.result()[0], "503")
        self.assertEqual(saved, ["submitted"])

    def test_skip_redirect_survives_transition_without_reopening_setup(self):
        stage = Bottle()
        done = Event()
        self.server.routes = (stage, done, True)

        @stage.post("/api/skip")
        def skip():
            finish_setup_step()
            return "ok"

        stage.get("/skip-success", callback=lambda: "confirmed")
        self.assertEqual(self.call("/api/skip", "POST"), ("200", b"ok"))
        self.assertTrue(done.is_set())
        self.assertEqual(self.call("/api/skip", "POST")[0], "503")
        self.server.routes = (Bottle(), Event(), False)
        self.assertEqual(self.call("/skip-success"), ("200", b"confirmed"))
        self.assertEqual(self.call("/api/skip", "POST")[0], "404")

    def test_shared_assets_and_language_keys_are_available_between_stages(self):
        self.assertEqual(self.call("/")[0], "503")
        for path in [
            "app.js",
            "base.css",
            "app.css",
            "groups.css",
            "images/logo.webp",
        ]:
            status, body = self.call("/static/" + path)
            self.assertEqual(status, "200", path)
            self.assertTrue(body, path)
        keys = []
        for lang in LANGUAGES:
            status, data = self.call(f"/static/i18n/{lang}.json")
            self.assertEqual(status, "200")
            catalog = json.loads(data)
            self.assertIn("Find releases", catalog)
            for key, translation in catalog.items():
                self.assertCountEqual(
                    re.findall(r"{\w+}", key),
                    re.findall(r"{\w+}", translation),
                    (lang, key),
                )
            keys.append(set(catalog))
        for lang, messages in zip(LANGUAGES, keys, strict=True):
            self.assertEqual(keys[0], messages, lang)

    def test_userscript_messages_cover_all_languages_and_preserve_arguments(self):
        path = Path(__file__).parents[1] / "quasarr/web/userscripts/ui.json"
        messages = json.loads(path.read_text(encoding="utf-8"))
        self.assertCountEqual(messages, LANGUAGES)
        for language, catalog in messages.items():
            self.assertEqual(catalog.keys(), messages["de"].keys())
            for key, value in catalog.items():
                self.assertTrue(value.strip(), (language, key))
                self.assertCountEqual(
                    re.findall(r"{\w+}", key),
                    re.findall(r"{\w+}", value),
                    (language, key),
                )
