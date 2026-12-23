"""Grabs through the SABnzbd API while the downloader cannot take the links."""

import json
import re
import tempfile
import threading
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults
from xml.sax.saxutils import quoteattr

from bottle import Bottle
from test_haul_backend import _CONFIG, _LINK, _Haul
from test_pyload_backend import _KEY, _Pyload

from quasarr.api.arr import setup_arr_routes
from quasarr.downloads import download
from quasarr.downloads.backends import (
    haul_http,
    pyload_http,
    removal_pending,
    submit,
)
from quasarr.downloads.packages import delete_package
from quasarr.providers import shared_state
from quasarr.providers.utils import generate_download_link
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

_RELEASE = "Synthetic.Release.S01E01"
_URL = "https://source.invalid/releases/synthetic"
_PENDING = "The previous download is still being removed. Try again later."
_LINKS = {
    "direct": [[_LINK, "test"]],
    "auto": [["https://crypter.invalid/container/synthetic", "hide"]],
}


class TransientSubmissionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                shared_state,
                "values",
                {
                    "database": DataBase,
                    "config": Config,
                    "external_address": "http://quasarr.invalid",
                },
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Config("Downloader")
        self.config.save_many(
            {
                "backend": "haul",
                **{"haul_" + key: value for key, value in _CONFIG.items()},
                "pyload_url": "http://pyload.invalid:8000",
                "pyload_token": _KEY,
                "pyload_done_dir": "/downloads",
                "pyload_import_root": "/imports",
            }
        )
        self.haul = _Haul()
        self.pyload = _Pyload()
        # Both backends share the requests module, so dispatch on the host.
        self.offline = False
        self.enterContext(
            patch.object(haul_http.requests, "request", side_effect=self.request)
        )
        self.enterContext(patch.object(pyload_http, "READ_TTL_SECONDS", 0))
        self.enterContext(patch.object(pyload_http, "_reads", {}))
        self.enterContext(
            patch.dict(
                "quasarr.downloads.AUTO_DECRYPT_PATTERNS",
                {"hide": re.compile(r"crypter\.invalid")},
            )
        )
        self.source = MagicMock(spec=["get_download_links"])
        self.stats = MagicMock()
        for name, options in (
            ("get_download_sources", {"return_value": {"xx": self.source}}),
            ("filter_offline_links", {"side_effect": lambda links, **_: links}),
            (
                "decrypt_links_if_hide",
                {"return_value": {"status": "success", "results": [_LINK]}},
            ),
            ("clear_hostname_issue", {}),
            ("send_notification", {}),
            ("send_tracked_notification", {"return_value": {}}),
            ("StatsHelper", {"return_value": self.stats}),
        ):
            self.enterContext(patch(f"quasarr.downloads.{name}", **options))
        self.app = Bottle()
        self.app.catchall = False
        setup_arr_routes(self.app)

    def request(self, method, url, **kwargs):
        if self.offline:
            raise haul_http.requests.ConnectionError("synthetic outage")
        server = self.pyload if "pyload.invalid" in url else self.haul
        return server.request(method, url, **kwargs)

    def call(self, **environ):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO="/api", HTTP_USER_AGENT="Sonarr/4.0.0.0", **environ)
        return json.loads(
            b"".join(
                self.app(env, lambda status, *_: self.assertEqual("200 OK", status))
            )
        )

    def addurl(self):
        with patch.dict(
            shared_state.values, {"internal_address": "http://quasarr.invalid"}
        ):
            link = generate_download_link(shared_state, _RELEASE, _URL, 1, "", "", "xx")
        return self.call(
            QUERY_STRING=urlencode({"mode": "addurl", "name": link, "cat": "tv"})
        )

    def addfile(self, *titles):
        body = b""
        for title in titles or (_RELEASE,):
            nzb = (
                f"<nzb><file title={quoteattr(title)} url={quoteattr(_URL)} "
                'size_mb="1" password="" imdb_id="" source_key="xx"/></nzb>'
            )
            body += (
                "--synthetic\r\n"
                'Content-Disposition: form-data; name="name"; filename="a.nzb"\r\n'
                f"Content-Type: application/x-nzb\r\n\r\n{nzb}\r\n"
            ).encode()
        body += b"--synthetic--\r\n"
        return self.call(
            REQUEST_METHOD="POST",
            QUERY_STRING="cat=tv",
            CONTENT_TYPE="multipart/form-data; boundary=synthetic",
            CONTENT_LENGTH=str(len(body)),
            **{"wsgi.input": BytesIO(body)},
        )

    def cases(self):
        for kind, links in _LINKS.items():
            for add in (self.addurl, self.addfile):
                self.source.get_download_links.return_value = {"links": links}
                with self.subTest(links=kind, add=add.__name__):
                    yield kind, add

    def assert_not_submitted(self, response, reason=None):
        self.assertIs(False, response["status"])
        self.assertEqual([], response["nzo_ids"])
        self.assertTrue(response["quasarr_error"])
        self.assertTrue(response["error"])
        if reason:
            self.assertEqual(reason, response["error"])
        for table in ("failed", "protected"):
            self.assertFalse(DataBase(table).retrieve_all_titles(), table)
        self.stats.increment_failed_downloads.assert_not_called()

    def assert_accepted(self, response):
        self.assertIs(True, response["status"])
        self.assertNotIn("error", response)
        (package_id,) = response["nzo_ids"]
        return package_id

    def test_outage_is_reported_without_an_id_and_can_be_retried(self):
        for backend in ("haul", "pyload"):
            self.config.save("backend", backend)
            for _, add in self.cases():
                self.offline = True
                self.assert_not_submitted(add())
                self.offline = False
                package_id = self.assert_accepted(add())
                self.assertTrue(delete_package(shared_state, package_id))

    def test_pending_removal_is_reported_without_an_id_and_can_be_retried(self):
        for backend in ("haul", "pyload"):
            self.config.save("backend", backend)
            for _, add in self.cases():
                package_id = self.assert_accepted(add())
                self.offline = True
                self.assertFalse(delete_package(shared_state, package_id))
                self.assertTrue(removal_pending(shared_state, package_id))
                self.assert_not_submitted(add(), _PENDING)
                self.offline = False
                self.assertEqual(package_id, self.assert_accepted(add()))
                self.assertTrue(delete_package(shared_state, package_id))

    def test_removal_that_finishes_right_after_the_refusal_is_no_failure(self):
        def refuse(state, request):
            self.offline = True
            result = submit(state, request)
            self.offline = False
            delete_package(state, request.package_id)
            self.assertFalse(removal_pending(state, request.package_id))
            return result

        for _, add in self.cases():
            package_id = self.assert_accepted(add())
            self.offline = True
            self.assertFalse(delete_package(shared_state, package_id))
            with patch("quasarr.downloads.backends.submit", refuse):
                self.assert_not_submitted(add(), _PENDING)

    def test_jdownloader_that_gives_up_is_reported_without_an_id(self):
        self.config.save("backend", "jdownloader")
        with (
            patch.object(
                shared_state,
                "run_device_request",
                side_effect=lambda *_, default=None, **__: default,
            ),
            patch("quasarr.downloads.package_id_exists", return_value=False),
        ):
            for _, add in self.cases():
                self.assert_not_submitted(add(), "JDownloader is unavailable.")

    def test_rejected_links_keep_the_failed_release_or_captcha(self):
        self.haul.link_outcome = 422
        for kind, add in self.cases():
            package_id = self.assert_accepted(add())
            table, other = (
                ("failed", "protected") if kind == "direct" else ("protected", "failed")
            )
            self.assertTrue(DataBase(table).retrieve(package_id))
            self.assertFalse(DataBase(other).retrieve(package_id))
            DataBase(table).delete(package_id)

    def test_upload_keeps_accepted_ids_when_another_file_is_not_submitted(self):
        self.source.get_download_links.return_value = {"links": _LINKS["direct"]}

        def first_only(state, request):
            self.offline = request.title != _RELEASE
            return submit(state, request)

        with patch("quasarr.downloads.backends.submit", first_only):
            self.assert_accepted(self.addfile(_RELEASE, "Synthetic.Release.S01E02"))

    def test_native_grab_still_sees_the_lost_connection(self):
        for _ in self.cases():
            self.offline = True
            with shared_state.reconnect_without_waiting():
                result = download(
                    shared_state,
                    "Sonarr/4.0.0.0",
                    "tv",
                    _RELEASE,
                    _URL,
                    1,
                    None,
                    None,
                    "xx",
                )
                self.assertTrue(shared_state.connection_lost())
            self.assertIsNone(result["package_id"])
            self.assertNotIn("failed", result)


if __name__ == "__main__":
    unittest.main()
