# -*- coding: utf-8 -*-
"""Hide releases wait as protected packages for the userscript or the runtime."""

import json
import sys
import tempfile
import threading
import unittest
import zlib
from base64 import urlsafe_b64encode
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from bottle import Bottle

from quasarr.api.captcha import setup_captcha_routes
from quasarr.api.companion import setup_companion_routes
from quasarr.downloads import process_links
from quasarr.downloads.linkcrypters.hide import hide_links_first
from quasarr.providers import shared_state
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

PACKAGE_ID = "Quasarr_tv_" + "a" * 32
HIDE = "https://hide.cx/container/synthetic-one"
HIDE_TWO = "https://hide.cx/fc/Container/SYNTHETIC2.html"
FILECRYPT = "https://filecrypt.invalid/Container/SYNTHETIC3.html"
FILES = ["https://rapidgator.net/file/a", "https://rapidgator.net/file/b"]


class HideProtectedPackageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                shared_state,
                "values",
                {
                    "database": DataBase,
                    "config": Config,
                    "external_address": "http://quasarr.invalid",
                    "internal_address": "http://quasarr.invalid",
                },
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        for target, options in (
            (
                "quasarr.downloads.filter_offline_links",
                {"side_effect": lambda x, **_: x},
            ),
            ("quasarr.downloads.send_tracked_notification", {"return_value": {}}),
            ("quasarr.downloads.send_notification", {}),
            ("quasarr.downloads.update_release_notification", {}),
            ("quasarr.api.companion.update_release_notification", {}),
            ("quasarr.api.captcha.submission_ready", {"return_value": True}),
            ("quasarr.providers.auth.is_auth_enabled", {"return_value": False}),
        ):
            self.enterContext(patch(target, **options))
        self.submit = self.enterContext(
            patch("quasarr.downloads.download_package", return_value=True)
        )
        self.app = Bottle()
        setup_captcha_routes(self.app)
        setup_companion_routes(self.app)

    def grab(self, *links):
        result = process_links(
            shared_state,
            {"links": [list(link) for link in links]},
            "Synthetic.Release.S02E07-GRP",
            "synthetic",
            PACKAGE_ID,
            None,
            "https://source.invalid/release",
            1,
            "XX",
        )
        self.assertTrue(result["success"])
        self.assertNotIn("failed", result)

    def request(self, method, path, query="", body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        captured = {}

        def start_response(status, headers, exc_info=None):
            captured.update(status=int(status.split()[0]), headers=dict(headers))

        chunks = self.app(
            {
                "REQUEST_METHOD": method,
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "CONTENT_TYPE": "application/json",
                "CONTENT_LENGTH": str(len(raw)),
                "SERVER_NAME": "quasarr.invalid",
                "SERVER_PORT": "80",
                "SERVER_PROTOCOL": "HTTP/1.1",
                "wsgi.url_scheme": "http",
                "wsgi.input": BytesIO(raw),
                "wsgi.errors": sys.stderr,
            },
            start_response,
        )
        return captured["status"], captured["headers"], b"".join(chunks).decode()

    def helper(self, method, endpoint, **body):
        path = f"/sponsors_helper/api/{endpoint}/"
        query = "apikey=" + str(Config("API").get("key"))
        return self.request(method, path, query, body)

    def poll(self):
        status, _, body = self.helper(
            "POST", "to_decrypt", supported_urls=["filecrypt.", "hide."]
        )
        return json.loads(body)["to_decrypt"] if status == 200 else None

    def stored(self, table="protected"):
        raw = DataBase(table).retrieve(PACKAGE_ID)
        return json.loads(raw) if raw else None

    def manual_url(self):
        """Follow /captcha the way a user without automatic solving does."""
        status, headers, _ = self.request("GET", "/captcha")
        location = urlsplit(headers["Location"])
        self.assertEqual((303, "/captcha/hide"), (status, location.path))
        with patch("quasarr.api.captcha.view.challenge") as challenge:
            challenge.return_value = ""
            self.request("GET", location.path, location.query)
        return challenge.call_args.args[3]

    def test_grab_keeps_every_container_and_submits_nothing(self):
        links = [[HIDE, "rapidgator"], [HIDE_TWO, "ddownload"]]
        self.grab(*links)
        self.assertEqual(links, self.stored()["links"])
        self.assertIsNone(self.stored("failed"))
        self.submit.assert_not_called()

    def test_free_user_opens_hide_and_the_userscript_result_is_submitted(self):
        # Without a whitelist rapidgator is preferred, which must not win here.
        self.grab([FILECRYPT, "rapidgator"], [HIDE, "ddownload"])
        url = self.manual_url()
        self.assertTrue(url.startswith(HIDE + "?transfer_url="))
        self.assertEqual([PACKAGE_ID], parse_qs(urlsplit(url).query)["pkg_id"])

        packed = zlib.compress("\n".join(FILES).encode())[2:-4]
        self.request(
            "GET",
            "/captcha/quick-transfer",
            urlencode(
                {"pkg_id": PACKAGE_ID, "links": urlsafe_b64encode(packed).decode()}
            ),
        )
        self.assertEqual(FILES, self.submit.call_args.args[0])
        self.assertIsNone(self.stored())

    def test_free_user_keeps_the_requested_episode(self):
        self.grab([HIDE + "?season=2&episode=7", "rapidgator"])
        query = parse_qs(urlsplit(self.manual_url()).query)
        self.assertEqual((["2"], ["7"]), (query["season"], query["episode"]))

    def test_runtime_gets_hide_first_and_its_links_are_submitted(self):
        self.grab(
            [FILECRYPT, "rapidgator"], [HIDE, "ddownload"], [HIDE_TWO, "ddownload"]
        )
        job = self.poll()
        self.assertEqual([HIDE, HIDE_TWO, FILECRYPT], [url for url, _ in job["url"]])
        status, _, _ = self.helper(
            "POST",
            "download",
            name=job["name"],
            package_id=job["id"],
            urls=FILES,
            password=job["password"],
            notification={"solvers": [], "duration_seconds": 1},
        )
        self.assertEqual(200, status)
        self.assertEqual(FILES, self.submit.call_args.args[0])
        self.assertIsNone(self.stored())

    def test_exhausted_runtime_leaves_the_package_to_the_userscript(self):
        self.grab([HIDE, "rapidgator"])
        self.assertIsNotNone(self.poll())
        _, _, body = self.helper(
            "DELETE",
            "fail",
            package_id=PACKAGE_ID,
            reason="after 3 attempts",
            exhausted=True,
        )
        self.assertTrue(json.loads(body)["manual_required"])
        self.assertIsNone(self.stored("failed"))
        self.assertIsNone(self.poll())
        self.assertTrue(self.manual_url().startswith(HIDE))

    def test_empty_runtime_result_leaves_the_package_to_the_userscript(self):
        self.grab([HIDE, "rapidgator"])
        self.poll()
        self.helper(
            "POST",
            "download",
            package_id=PACKAGE_ID,
            urls=[],
            notification={"solvers": []},
        )
        self.assertTrue(self.stored()["disabled"])
        self.assertIsNone(self.stored("failed"))

    def test_final_runtime_errors_still_fail_the_release(self):
        for reason, exhausted in (
            ("Episode not present in link container", False),
            ("Package is offline (0 files online)", True),
        ):
            with self.subTest(reason):
                self.grab([HIDE + "?season=2&episode=7", "rapidgator"])
                self.poll()
                self.helper(
                    "DELETE",
                    "fail",
                    package_id=PACKAGE_ID,
                    reason=reason,
                    exhausted=exhausted,
                )
                self.assertIsNone(self.stored())
                self.assertIn(reason, str(self.stored("failed")))
                DataBase("failed").delete(PACKAGE_ID)

    def test_hide_first_keeps_the_mirror_order_otherwise(self):
        self.assertEqual(
            [["https://hide.cx/b"], ["https://hide.cx/a"], ["https://x.invalid"]],
            hide_links_first(
                [["https://x.invalid"], ["https://hide.cx/b"], ["https://hide.cx/a"]]
            ),
        )


if __name__ == "__main__":
    unittest.main()
