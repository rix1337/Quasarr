"""What the web listener sends over the wire: compression, revalidation and caching."""

import gzip
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from quasarr.api import create_app
from quasarr.providers import auth, shared_state, web_server
from quasarr.providers.version import get_version
from quasarr.web.packages import render_packages_content

API_KEY = "fixture-api-key"
REVALIDATE = "public, max-age=0, must-revalidate"


class TransferCase(unittest.TestCase):
    def setUp(self):
        self.server = web_server.Server()

    def call(self, path, method="GET", query="", **fields):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO=path, REQUEST_METHOD=method, QUERY_STRING=query)
        env.update({f"HTTP_{name.upper()}": value for name, value in fields.items()})
        sent = {}

        def start(status, headers, *args):
            names = [name.lower() for name, _ in headers]
            self.assertEqual(len(names), len(set(names)), names)
            sent.update({name.lower(): value for name, value in headers})
            sent["status"] = int(status.split()[0])

        result = self.server(env, start)
        try:
            body = b"".join(result)
        finally:
            if hasattr(result, "close"):
                result.close()
        if method != "HEAD" and "content-length" in sent:
            self.assertEqual(int(sent["content-length"]), len(body))
        return sent, body


class StaticTransferTests(TransferCase):
    path = "/static/packages.js"

    def setUp(self):
        super().setUp()
        self.raw = (web_server._STATIC / "packages.js").read_bytes()

    def test_text_is_compressed_only_for_clients_that_accept_it(self):
        accepting = ("gzip", "gzip, deflate, br", "GZIP;q=0.5", "*", "br, *;q=0.1")
        refusing = (
            "",
            "br",
            "identity",
            "gzip;q=0",
            "gzip; q=0.000",
            "*;q=0",
            "gzip;q=0, *",
            "gzip;q=broken",
            "identity, gzip;q=0.5",
        )
        for value in (*accepting, *refusing):
            with self.subTest(accept=value):
                headers, body = self.call(self.path, accept_encoding=value)
                self.assertEqual(headers["status"], 200)
                self.assertEqual(headers["vary"], "Accept-Encoding")
                self.assertIn("javascript", headers["content-type"])
                if value in accepting:
                    self.assertEqual(headers["content-encoding"], "gzip")
                    self.assertLess(len(body) * 2, len(self.raw))
                    body = gzip.decompress(body)
                else:
                    self.assertNotIn("content-encoding", headers)
                self.assertEqual(body, self.raw)
        headers, body = self.call(self.path)
        self.assertNotIn("content-encoding", headers)
        self.assertEqual(body, self.raw)

    def test_images_and_tiny_files_are_sent_as_they_are(self):
        headers, body = self.call("/static/images/logo.webp", accept_encoding="gzip")
        self.assertNotIn("content-encoding", headers)
        self.assertEqual(
            body, (web_server._STATIC / "images" / "logo.webp").read_bytes()
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "tiny.js").write_text("let a = 1;" * 5)
            with patch.object(web_server, "_STATIC", root):
                headers, _ = self.call("/static/tiny.js", accept_encoding="gzip")
        self.assertNotIn("content-encoding", headers)

    def test_a_file_is_compressed_once(self):
        web_server._gzipped.cache_clear()
        with patch.object(
            web_server.gzip, "compress", side_effect=gzip.compress
        ) as compress:
            for _ in range(3):
                self.call(self.path, accept_encoding="gzip")
        self.assertEqual(compress.call_count, 1)
        self.assertIsNotNone(web_server._gzipped.cache_info().maxsize)

    def test_each_copy_revalidates_with_its_own_tag(self):
        plain, _ = self.call(self.path)
        packed, _ = self.call(self.path, accept_encoding="gzip")
        self.assertNotEqual(plain["etag"], packed["etag"])
        for accept, tag in (("", plain["etag"]), ("gzip", packed["etag"])):
            for known in (tag, f"W/{tag}", f'"other", {tag}', "*"):
                with self.subTest(accept=accept, known=known):
                    headers, body = self.call(
                        self.path, accept_encoding=accept, if_none_match=known
                    )
                    self.assertEqual((headers["status"], body), (304, b""))
                    self.assertEqual(headers["etag"], tag)
                    self.assertEqual(headers["vary"], "Accept-Encoding")
                    self.assertNotIn("content-encoding", headers)
        headers, _ = self.call(
            self.path, accept_encoding="gzip", if_none_match=plain["etag"]
        )
        self.assertEqual(headers["status"], 200)

    def test_changed_content_wins_over_an_older_file_date(self):
        headers, _ = self.call(
            self.path,
            if_none_match='"previous-build"',
            if_modified_since="Fri, 01 Jan 2100 00:00:00 GMT",
        )
        self.assertEqual(headers["status"], 200)
        headers, _ = self.call(
            self.path, if_modified_since="Fri, 01 Jan 2100 00:00:00 GMT"
        )
        self.assertEqual(headers["status"], 304)

    def test_head_matches_get_without_a_body(self):
        for accept in ("", "gzip"):
            with self.subTest(accept=accept):
                expected, _ = self.call(self.path, accept_encoding=accept)
                headers, body = self.call(self.path, "HEAD", accept_encoding=accept)
                self.assertEqual(body, b"")
                for name in ("status", "content-length", "etag", "vary"):
                    self.assertEqual(headers[name], expected[name])
                self.assertEqual(
                    headers.get("content-encoding"), expected.get("content-encoding")
                )

    def test_ranges_address_the_uncompressed_file(self):
        headers, body = self.call(
            self.path, accept_encoding="gzip", range="bytes=10-19"
        )
        self.assertEqual((headers["status"], body), (206, self.raw[10:20]))
        self.assertNotIn("content-encoding", headers)
        self.assertEqual(headers["content-range"], f"bytes 10-19/{len(self.raw)}")
        # Continuing a compressed copy with plain bytes would corrupt it.
        packed, _ = self.call(self.path, accept_encoding="gzip")
        self.assertNotIn("accept-ranges", packed)
        headers, body = self.call(
            self.path,
            accept_encoding="gzip",
            range="bytes=10-19",
            if_range=packed["etag"],
        )
        self.assertEqual(headers["status"], 200)
        self.assertEqual(gzip.decompress(body), self.raw)
        headers, body = self.call(
            self.path,
            range="bytes=10-19",
            if_range=headers["etag"].replace("-gzip", ""),
        )
        self.assertEqual((headers["status"], body), (206, self.raw[10:20]))

    def test_missing_and_outside_paths_stay_refused(self):
        for name in (
            "missing.js",
            "../layout.py",
            "../../../pyproject.toml",
            "",
            "i18n",
        ):
            with self.subTest(name=name):
                headers, _ = self.call("/static/" + name, accept_encoding="gzip")
                self.assertIn(headers["status"], (403, 404))
        self.assertEqual(self.call("/static/a\0.js")[0]["status"], 404)

    def test_only_the_running_build_is_cached_for_good(self):
        current = web_server.asset_version()
        self.assertTrue(current.startswith(get_version() + "-"))
        headers, _ = self.call(self.path, query=f"v={current}")
        self.assertEqual(
            headers["cache-control"], "public, max-age=31536000, immutable"
        )
        # The bare release repeats across beta builds and development edits.
        stale = ("", "v=", "v=7.0.3", f"v={get_version()}", f"v={current}0")
        for query in stale:
            with self.subTest(query=query):
                headers, _ = self.call(self.path, query=query)
                self.assertEqual(headers["cache-control"], REVALIDATE)
        headers, _ = self.call("/static/missing.js", query=f"v={current}")
        self.assertNotIn("immutable", headers.get("cache-control", ""))

    def test_an_edited_file_gets_a_new_url_and_content(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            asset = root / "app.js"
            asset.write_text("const a = 1;\n" * 200)
            with patch.object(web_server, "_STATIC", root):
                before = web_server.asset_version()
                first, _ = self.call(
                    "/static/app.js", query=f"v={before}", accept_encoding="gzip"
                )
                asset.write_text("const a = 2;\n" * 200)
                os.utime(asset, (1, 1))
                self.assertNotEqual(web_server.asset_version(), before)
                headers, body = self.call(
                    "/static/app.js", query=f"v={before}", accept_encoding="gzip"
                )
        self.assertIn("immutable", first["cache-control"])
        self.assertEqual(headers["cache-control"], REVALIDATE)
        self.assertNotEqual(headers["etag"], first["etag"])
        self.assertIn(b"a = 2", gzip.decompress(body))


class PackagesTransferTests(TransferCase):
    path = "/api/packages/content"

    def setUp(self):
        super().setUp()
        self.downloads = {
            "queue": [
                {
                    "name": f"Synthetic.Übung.S01E{number:02}",
                    "cat": "tv",
                    "nzo_id": f"Quasarr_tv_{number:032x}",
                    "percentage": number,
                }
                for number in range(20)
            ],
            "history": [
                {
                    "name": "Synthetic.Movie",
                    "category": "movies",
                    "nzo_id": "failed",
                    "status": "Failed",
                    "fail_message": "Unknown error",
                    "storage": "/downloads/Synthetic.Movie",
                }
            ],
        }
        self.enterContext(
            patch.object(
                shared_state, "values", {"config": lambda _: {}, "helper_active": False}
            )
        )
        self.enterContext(patch.object(auth, "is_auth_enabled", return_value=False))
        for module in (
            "quasarr.providers.auth.Config",
            "quasarr.providers.html_templates.Config",
        ):
            self.enterContext(patch(module, return_value={"key": API_KEY}))
        for name, value in (
            ("_downloads", lambda: self.downloads),
            ("_pyload_ids", lambda _: set()),
            ("selected_backend", lambda _: "jdownloader"),
        ):
            self.enterContext(patch(f"quasarr.api.packages.{name}", value))
        app = create_app()
        app.catchall = False
        self.server.routes = (app, Event(), False)

    def poll(self, **fields):
        return self.call(self.path, x_api_key=API_KEY, **fields)

    def test_refresh_is_compressed_on_request(self):
        plain, expected = self.poll()
        self.assertNotIn("content-encoding", plain)
        self.assertEqual(plain["vary"], "Accept-Encoding")
        packed, body = self.poll(accept_encoding="gzip, deflate, br")
        self.assertEqual(packed["content-encoding"], "gzip")
        self.assertEqual(packed["vary"], "Accept-Encoding")
        self.assertEqual(packed["content-type"], plain["content-type"])
        self.assertEqual(gzip.decompress(body), expected)
        self.assertLess(len(body) * 10, len(expected))
        refused, body = self.poll(accept_encoding="gzip;q=0")
        self.assertNotIn("content-encoding", refused)
        self.assertEqual(body, expected)

    def test_empty_list_and_rejected_requests_stay_uncompressed(self):
        self.downloads = {}
        headers, body = self.poll(accept_encoding="gzip")
        self.assertNotIn("content-encoding", headers)
        self.assertIn(b"No packages", body)
        headers, _ = self.call(self.path, accept_encoding="gzip")
        self.assertEqual(headers["status"], 401)
        self.assertNotIn("content-encoding", headers)

    def test_compressed_refresh_holds_no_secret_and_pages_stay_uncompressed(self):
        # Titles come from other sites, so nothing secret may share their compression.
        headers, page = self.call("/packages", accept_encoding="gzip")
        self.assertEqual(headers["status"], 200)
        self.assertNotIn("content-encoding", headers)
        page = page.decode()
        token = re.search(r'name="browser-action" content="([^"]+)"', page)[1]
        self.assertIn(json.dumps(API_KEY), page)
        fragment = gzip.decompress(self.poll(accept_encoding="gzip")[1]).decode()
        self.assertEqual(
            fragment, render_packages_content(self.downloads, backend="jdownloader")
        )
        for secret in (API_KEY, token, "csrf", "apikey"):
            self.assertNotIn(secret, fragment)

    def test_pages_and_catalogs_use_the_tag_of_the_running_build(self):
        _, page = self.call("/packages")
        refs = re.findall(r"""(?:src|href)=["'](/static/[^"']+)""", page.decode())
        self.assertTrue(refs)
        for ref in set(refs):
            path, _, query = ref.partition("?")
            headers, _ = self.call(path, query=query)
            self.assertIn("immutable", headers["cache-control"], ref)


if __name__ == "__main__":
    unittest.main()
