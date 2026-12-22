"""Public SAB behavior through a backend switch and interrupted Haul work."""

import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from bottle import Bottle
from test_haul_backend import _CONFIG, _ID, _LINK, _TITLE, _Haul
from test_pyload_backend import _KEY, _Pyload

from quasarr.api.arr import setup_arr_routes
from quasarr.downloads import package_id_exists, submit_final_download_urls
from quasarr.downloads.backends import pyload_http, removal_pending
from quasarr.downloads.backends.haul import HaulBackend, owns
from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.downloads.packages import delete_package
from quasarr.providers import shared_state
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                shared_state, "values", {"database": DataBase, "config": Config}
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Config("Downloader")
        self.config.save_many(
            {"backend": "haul", **{"haul_" + k: v for k, v in _CONFIG.items()}}
        )
        self.server = _Haul()
        self.enterContext(
            patch(
                "quasarr.downloads.backends.haul_http.requests.request",
                self.server.request,
            )
        )
        self.app = Bottle()
        self.app.catchall = False
        setup_arr_routes(self.app)

    def api(self, mode, **kwargs):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO="/api", QUERY_STRING=urlencode(dict(mode=mode, **kwargs)))
        result = b"".join(
            self.app(env, lambda status, *_: self.assertEqual(status, "200 OK"))
        )
        return json.loads(result)

    def test_ambiguous_captcha_handoff_stays_on_haul_after_switch(self):
        db = DataBase("protected")
        db.update_store(
            _ID,
            json.dumps(
                dict(
                    title=_TITLE,
                    links=[[_LINK, "test"]],
                    password="download",
                    archive_password="archive",
                )
            ),
        )
        self.server.link_outcome = "timeout"
        with patch("quasarr.downloads.update_release_notification"):
            result = submit_final_download_urls(
                shared_state, [_LINK], _TITLE, "archive", _ID, remove_protected=True
            )
        self.assertTrue(result["success"])
        self.assertFalse(db.retrieve(_ID))
        body = next(
            kw["json"] for method, path, kw in self.server.calls if path == "links"
        )
        self.assertEqual(
            (body["passwords"], body["downloadPassword"]), ("archive", "download")
        )
        self.config.save("backend", "jdownloader")
        self.server.package_readable = False
        with (
            patch.object(JDownloaderBackend, "remove", side_effect=AssertionError),
            patch.object(JDownloaderBackend, "submit", side_effect=AssertionError),
        ):
            self.assertTrue(package_id_exists(shared_state, _ID))
            self.assertTrue(
                submit_final_download_urls(
                    shared_state, [_LINK], _TITLE, "archive", _ID
                )["success"]
            )
            queue = self.api("queue")["queue"]
            self.assertIn("haul", queue["unavailable_backends"])
            self.assertEqual(queue["slots"][0]["nzo_id"], _ID)
            self.assertEqual(self.api("history")["history"]["slots"], [])
            self.server.package_readable = True
            self.server.download(name="Example.7z.001")
            self.assertEqual(self.api("history")["history"]["slots"], [])
            self.server.packages[0]["extract"] = "done"
            self.server.contents.append(self.server.file_entry("Example.pdf", 10))
            slot = self.api("history")["history"]["slots"][0]
            self.assertEqual((slot["nzo_id"], slot["status"]), (_ID, "Completed"))
            self.assertTrue(slot["storage"].startswith("/imports/Quasarr/"))
            for _ in range(2):
                self.assertTrue(self.api("history", name="delete", value=_ID)["status"])
        self.assertEqual(sum(path == "links" for _, path, _ in self.server.calls), 1)
        self.assertFalse(owns(shared_state, _ID))
        self.assertFalse(self.server.folder)

    def test_delete_during_ambiguous_handoff_survives_switch_and_outage(self):
        self.server.link_outcome = "timeout"
        result = submit_final_download_urls(shared_state, [_LINK], _TITLE, "", _ID)
        self.assertTrue(result["success"])
        self.config.save("backend", "jdownloader")
        self.server.package_readable = False
        self.assertFalse(self.api("queue", name="delete", value=_ID)["status"])
        self.assertTrue(owns(shared_state, _ID))
        self.server.package_readable = True
        self.assertEqual(self.api("queue")["queue"]["slots"], [])
        self.assertEqual(self.server.collector, [])
        self.assertFalse(owns(shared_state, _ID))

    def grab(self):
        return submit_final_download_urls(shared_state, [_LINK], _TITLE, "", _ID)

    def test_new_grab_keeps_the_choice_about_files_in_haul(self):
        for delete_files in (False, True):
            with self.subTest(delete_files):
                self.server.calls.clear()
                self.assertTrue(self.grab()["success"])
                self.server.download()
                self.server.package_readable = False
                self.assertFalse(
                    delete_package(shared_state, _ID, delete_files=delete_files)
                )
                self.server.package_readable = True
                self.assertTrue(removal_pending(shared_state, _ID))
                self.assertTrue(self.grab()["success"])
                self.assertFalse(removal_pending(shared_state, _ID))
                self.assertEqual(
                    delete_files,
                    any(path == "files/delete" for _, path, _ in self.server.calls),
                )
                # The fake has one folder and would show the kept one as the new job's.
                self.server.folder = False
                self.assertTrue(delete_package(shared_state, _ID))

    def test_new_grab_keeps_the_choice_about_files_in_pyload(self):
        server = _Pyload()
        self.enterContext(patch.object(pyload_http.requests, "request", server.request))
        self.enterContext(patch.object(pyload_http, "READ_TTL_SECONDS", 0))
        self.enterContext(patch.object(pyload_http, "_reads", {}))
        self.config.save_many(
            {
                "backend": "pyload",
                "pyload_url": "http://pyload.invalid:8000",
                "pyload_token": _KEY,
                "pyload_done_dir": "/downloads",
                "pyload_import_root": "/imports",
            }
        )
        for delete_files in (False, True):
            with self.subTest(delete_files):
                server.scripts.clear()
                self.assertTrue(self.grab()["success"])
                server.outcomes = {"deletePackages": [429]}
                self.assertFalse(
                    delete_package(shared_state, _ID, delete_files=delete_files)
                )
                self.assertTrue(removal_pending(shared_state, _ID))
                self.assertTrue(self.grab()["success"])
                self.assertFalse(removal_pending(shared_state, _ID))
                ((_, password),) = server.scripts
                self.assertEqual(delete_files, password.endswith("[quasarr-delete]"))
                self.assertTrue(delete_package(shared_state, _ID))

    def test_missing_id_cannot_remove_first_owned_job(self):
        self.assertTrue(
            submit_final_download_urls(shared_state, [_LINK], _TITLE, "", _ID)[
                "success"
            ]
        )
        self.assertFalse(delete_package(shared_state, None))
        self.assertFalse(HaulBackend(shared_state, _CONFIG).remove(None))
        self.assertTrue(owns(shared_state, _ID))
        self.assertEqual(len(self.server.collector), 1)

    def test_truncated_plain_file_is_never_importable(self):
        self.assertTrue(
            submit_final_download_urls(shared_state, [_LINK], _TITLE, "", _ID)[
                "success"
            ]
        )
        self.server.download(loaded=1, size=12)
        self.assertEqual(self.api("history")["history"]["slots"], [])
        self.assertEqual(self.api("queue")["queue"]["slots"][0]["percentage"], 8)
