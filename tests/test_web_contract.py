"""Public helper and authenticated queue contracts through the production router."""

import io
import json
import re
import unittest
from functools import wraps
from threading import Event
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from test_custom_source import make_definition, post

from quasarr.api import create_app
from quasarr.providers import auth, shared_state, web_server
from quasarr.search.sources.helpers.custom_source import FetchResult
from quasarr.web.userscript import SCRIPTS


class WebContractTests(unittest.TestCase):
    def setUp(self):
        self.hosts = {
            "al": "zero.invalid",
            "he": "one.invalid",
            "sj": "two.invalid",
            "dj": "three.invalid",
        }
        self.enterContext(
            patch.object(shared_state, "values", {"config": lambda _: self.hosts})
        )
        self.enterContext(patch.object(auth, "is_auth_enabled", return_value=True))
        self.enterContext(patch.object(auth, "is_form_auth", return_value=True))
        self.enterContext(patch.object(auth, "Config", return_value={"key": "fixture"}))
        self.app = create_app()
        self.app.catchall = False
        self.server = web_server.Server()
        self.server.routes = (self.app, Event(), False)

    def call(self, path, key=None, method="GET", fields=None, payload=None):
        env = {}
        setup_testing_defaults(env)
        env["PATH_INFO"] = path
        env["REQUEST_METHOD"] = method
        if fields:
            data = urlencode(fields).encode()
            env.update(
                CONTENT_TYPE="application/x-www-form-urlencoded",
                CONTENT_LENGTH=str(len(data)),
            )
            env["wsgi.input"] = io.BytesIO(data)
        if payload is not None:
            data = json.dumps(payload).encode()
            env.update(CONTENT_TYPE="application/json", CONTENT_LENGTH=str(len(data)))
            env["wsgi.input"] = io.BytesIO(data)
        if key is not None:
            env["HTTP_X_API_KEY"] = key
        headers = {}

        def start(status, fields, *args):
            headers.update(fields)
            headers["status"] = int(status.split()[0])

        body = b"".join(self.server(env, start))
        return headers, body

    def preview(self, draft, **params):
        headers, body = self.call(
            "/api/custom-sources/preview",
            key="fixture",
            method="POST",
            payload={"definition": draft, **params},
        )
        self.assertEqual(headers["status"], 200, body)
        return json.loads(body)

    @patch("quasarr.search.sources.helpers.custom_source.fetch_markup")
    def test_examples_follow_category_and_use_the_configured_feed_form(self, fetch):
        draft = make_definition(
            feeds=[
                {
                    "category": 5000,
                    "method": "post",
                    "url": "https://{host}/latest",
                    "body": "limit=40",
                }
            ]
        )
        movie = post("Synthetic.Movie.2026.1080p", "/movie")
        show = post("Example.Show.S01E02.1080p", "/series")
        fetch.return_value = FetchResult(movie + show, None, 200)
        result = self.preview(draft, step="feed", category=5000)
        self.assertEqual(fetch.call_args.args[-1], {"limit": "40"})
        self.assertEqual(result["parsed"], 2)
        self.assertEqual(
            [x["title"] for x in result["examples"]], ["Example.Show.S01E02.1080p"]
        )

    @patch("quasarr.search.sources.helpers.custom_source.fetch_markup")
    def test_preview_searches_every_section_and_counts_a_release_once(self, fetch):
        draft = make_definition(
            search={
                "mode": "title",
                "categories": [2000],
                "urls": {
                    "2000": [
                        "https://{host}/first?q={q}",
                        "https://{host}/second?q={q}",
                    ]
                },
            }
        )
        other = post("Sample.Series.S02E01.1080p", "/series")
        movie = post("Sample.Movie.2026", "/movie")
        fetch.side_effect = [
            FetchResult(other, None, 200),
            FetchResult(movie + movie, None, 200),
        ]
        result = self.preview(draft, step="search", category=2000, query="Sample")
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result["parsed"], 1)
        self.assertIsInstance(result["warnings"], dict)
        self.assertTrue(result["quality"]["works"])
        self.assertEqual(result["matched_title"], "Sample.Movie.2026")

    @patch("quasarr.search.sources.helpers.custom_source.fetch_markup")
    def test_search_does_not_pass_when_source_returns_the_feed(self, fetch):
        draft = make_definition(
            search={
                "mode": "title",
                "url": "https://{host}/?s={q}",
                "categories": [2000],
            }
        )
        titles = ["Sample.Movie.2026", "Other.Movie.2025", "Third.Movie.2026"]
        fetch.return_value = FetchResult(
            "".join(post(title, f"/r/{i}") for i, title in enumerate(titles)), None, 200
        )
        feed = self.preview(draft, step="feed", category=2000)
        search = self.preview(
            draft,
            step="search",
            category=2000,
            query="Sample",
            feed_sample=feed["examples"],
        )
        self.assertTrue(search["quality"]["same_as_feed"])
        self.assertFalse(search["quality"]["works"])
        self.assertNotIn("matched_title", search)

    def test_destructive_browser_actions_need_confirmed_post(self):
        self.enterContext(patch.object(auth, "check_form_auth", return_value=True))
        self.enterContext(
            patch(
                "quasarr.providers.html_templates.Config",
                return_value={"key": "fixture"},
            )
        )
        self.enterContext(
            patch.object(shared_state, "get_db")
        ).return_value.retrieve_all_titles.return_value = None
        for path, target in [
            ("/regenerate-api-key", "quasarr.api.shared_state.generate_api_key"),
            ("/packages/delete/sample", "quasarr.api.packages.delete_package"),
            ("/captcha/delete/sample", "quasarr.api.captcha.delete_package"),
        ]:
            with self.subTest(path=path), patch(target, return_value=True) as mutate:
                headers, body = self.call(path)
                self.assertEqual(headers["status"], 200)
                token = re.search(rb'name="csrf" value="([a-f0-9]{64})"', body)[
                    1
                ].decode()
                self.assertIn(f'name="browser-action" content="{token}"'.encode(), body)
                for fields in [None, {"csrf": "wrong"}]:
                    self.assertEqual(
                        self.call(path, method="POST", fields=fields)[0]["status"], 403
                    )
                mutate.assert_not_called()
                result, _ = self.call(
                    path, method="POST", fields={"csrf": token, "title": "Film Ä"}
                )
                self.assertIn(result["status"], (200, 302, 303))
                mutate.assert_called_once()
                if "delete" in path:
                    self.assertEqual(mutate.call_args.args[-1], "Film Ä")

    def test_public_surface_is_explicit(self):
        routes = {
            (r.method, r.rule)
            for r in self.app.routes
            if getattr(r.callback, auth._AUTH_MODE_ATTR, None) == auth._AUTH_MODE_PUBLIC
        }
        expected = {
            ("GET", "/login"),
            ("POST", "/login"),
            ("GET", "/captcha/custom.user.js"),
        }
        expected.update(("GET", f"/captcha/{name}.user.js") for name in SCRIPTS)
        self.assertEqual(routes, expected)

    def test_protected_routes_reject_missing_credentials_before_dispatch(self):
        # Replace the business handlers with sentinels, keeping their auth metadata.
        # A failed assertion must never run a delete, restart or remote request.

        self.enterContext(patch.object(auth, "check_form_auth", return_value=False))
        for route in self.app.routes:
            mode = getattr(
                route.callback, auth._AUTH_MODE_ATTR, auth._AUTH_MODE_BROWSER
            )
            if mode == auth._AUTH_MODE_PUBLIC:
                continue
            with self.subTest(method=route.method, path=route.rule):

                @wraps(route.callback)
                def sentinel(*args, **kwargs):
                    return "unexpected dispatch"

                route.callback = sentinel
                route.reset()
                path = re.sub(r"<[^>]+>", "fixture", route.rule)
                headers, _ = self.call(path, method=route.method)
                if mode == auth._AUTH_MODE_API_KEY:
                    self.assertEqual(headers["status"], 401)
                    invalid, _ = self.call(path, "wrong", route.method)
                    self.assertEqual(invalid["status"], 403)
                else:
                    self.assertIn(headers["status"], (302, 303))
                    self.assertIn("/login", headers["Location"])

    def test_count_requires_key_and_returns_no_payload(self):
        with patch.object(shared_state, "get_db") as database:
            path = "/api/captcha/pending"
            self.assertEqual(self.call(path)[0]["status"], 401)
            self.assertEqual(self.call(path, "wrong")[0]["status"], 403)
            database.assert_not_called()
            database.return_value.count_keys.return_value = 3
            headers, body = self.call(path, "fixture")
            self.assertEqual(json.loads(body), {"count": 3})
            self.assertEqual(headers["Cache-Control"], "no-store")
            database.return_value.retrieve_all_titles.assert_not_called()

    def test_private_files_keep_public_install_paths_and_dynamic_metadata(self):
        for name, keys in SCRIPTS.items():
            with self.subTest(name=name):
                headers, body = self.call(f"/captcha/{name}.user.js")
                self.assertEqual(headers["status"], 200)
                self.assertIn("application/javascript", headers["Content-Type"])
                header, marker, script = body.partition(b"// ==/UserScript==")
                self.assertTrue(marker and script.strip())
                self.assertIn(b"@version", header)
                for key in keys:
                    self.assertIn(self.hosts[key].encode(), header)
                self.assertEqual(
                    self.call(f"/static/userscripts/{name}.user.js")[0]["status"], 404
                )
        self.hosts["he"] = "changed.invalid"
        current = self.call("/captcha/he.user.js")[1].partition(b"// ==/UserScript==")[
            0
        ]
        self.assertIn(b"changed.invalid", current)
        self.assertNotIn(b"one.invalid", current)
