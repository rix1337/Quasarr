"""pyLoad as the selected downloader, through the DDL API and the SABnzbd API."""

import json
import re
import tempfile
import threading
import unittest
from html import unescape
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from bottle import Bottle
from test_native_api import call
from test_native_api_haul import REFERENCE
from test_pyload_backend import _A, _KEY, _PLAIN, _TITLE, FAILED, PROCESSING, _Pyload

from quasarr.api.arr import setup_arr_routes
from quasarr.api.native import downloads as native_downloads
from quasarr.api.native import setup_native_routes
from quasarr.api.native.releases import encode_release_id
from quasarr.api.packages import setup_packages_routes
from quasarr.downloads import submit_final_download_urls
from quasarr.downloads.backends import haul, owner_for_delete, pyload, submit
from quasarr.downloads.backends import pyload_http as http
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.downloads.backends.job_store import Observations
from quasarr.providers import jd_cache, shared_state
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.actions import confirm_delete


class PyloadApiTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                shared_state, "values", {"database": DataBase, "config": Config}
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        for module, name, value in (
            (pyload, "_last_known", {}),
            (pyload, "_observed", Observations()),
            (pyload, "LINK_CHECK_TIMEOUT", 0),
            (pyload, "EXTRACTION_IDLE_TIME", 0),
            (http, "_reads", {}),
            (http, "READ_TTL_SECONDS", 0),
            (jd_cache, "_last_known", {}),
        ):
            self.enterContext(patch.object(module, name, value))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Config("Downloader")
        self.config.save_many(
            {
                "backend": "pyload",
                "pyload_url": "http://pyload.invalid:8000",
                "pyload_token": _KEY,
                "pyload_done_dir": "/downloads",
                "pyload_import_root": "/imports",
            }
        )
        Config("API").save("key", "synthetic-key")
        self.ready(True)
        self.server = _Pyload()
        self.enterContext(patch.object(http.requests, "request", self.server.request))
        for name, options in (
            ("get_download_sources", {"return_value": {}}),
            ("download", {"side_effect": self.download}),
            ("download_category_exists", {"return_value": True}),
        ):
            self.enterContext(patch(f"quasarr.api.native.{name}", **options))
        native_downloads.invalidate_snapshot()
        native_downloads._pending.clear()
        self.app = Bottle()
        self.app.catchall = False
        setup_native_routes(self.app)
        setup_arr_routes(self.app)

    def ready(self, ready):
        shared_state.update(
            "pyload_health",
            {"configured": True, "reachable": ready, "ready": ready, "reason": ""},
        )

    def download(self, *_, checked_package_id):
        result = submit(
            shared_state, DownloadRequest(checked_package_id, _TITLE, tuple(_A))
        )
        return {
            "package_id": checked_package_id,
            "title": _TITLE,
            "success": True,
            "failed": not result,
        }

    def native(self, method, path, **kwargs):
        native_downloads.invalidate_snapshot()
        return call(
            self.app,
            method,
            "/api/v1" + path,
            headers={"X-Api-Key": "synthetic-key", "User-Agent": "Sonarr/4.0.0.0"},
            **kwargs,
        )

    def grab(self):
        return self.native(
            "POST",
            "/downloads",
            body={
                "release_id": encode_release_id(REFERENCE),
                "download_category": "tv",
            },
        )

    def item(self):
        _, _, body = self.native("GET", "/downloads")
        self.assertEqual(1, body["total"], body)
        return body["items"][0], body["downloader_connected"]

    def sab(self, mode, **kwargs):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO="/api", QUERY_STRING=urlencode(dict(mode=mode, **kwargs)))
        return json.loads(
            b"".join(
                self.app(env, lambda status, *_: self.assertEqual(status, "200 OK"))
            )
        )

    def test_sabnzbd_api_always_reports_a_time_left_that_apps_can_parse(self):
        def check():
            for slot in self.sab("queue")["queue"]["slots"]:
                self.assertRegex(slot["timeleft"], r"^\d+:\d\d:\d\d$", slot)
                labels.add(slot["filename"])

        labels = set()
        self.grab()
        check()
        for status in (12, PROCESSING):
            self.server.finish(status)
            check()
        self.server.outcomes = {"getCollectorData": "timeout"}
        check()
        self.assertEqual(4, len(labels), labels)

    def test_grab_during_a_pending_removal_is_never_reported_as_accepted(self):
        _, _, body = self.grab()
        package_id = body["download"]["id"]
        self.item()
        self.server.finish(PROCESSING)
        self.assertEqual(503, self.native("DELETE", f"/downloads/{package_id}")[0])
        status, _, body = self.grab()
        self.assertEqual((503, "removal_failed"), (status, body["error"]["code"]))
        request = DownloadRequest(package_id, _TITLE, tuple(_A))
        self.assertEqual("rejected", submit(shared_state, request).status)
        self.server.finish()
        self.assertEqual("accepted", submit(shared_state, request).status)
        self.assertEqual(1, len(self.server.packages))
        self.assertEqual("queued", self.item()[0]["state"])

    def test_ddl_api_grab_progress_import_and_removal(self):
        status, _, body = self.grab()
        self.assertEqual((201, "queued"), (status, body["download"]["state"]))
        path = f"/downloads/{body['download']['id']}"
        self.assertEqual(200, self.grab()[0])
        self.assertEqual("queued", self.item()[0]["state"])
        for link in self.server.queued["links"]:
            link.update(status=12, size=100)
        self.server.running = [
            {"fid": link["fid"], "bleft": 50, "size": 100, "speed": 1}
            for link in self.server.queued["links"]
        ]
        item, connected = self.item()
        self.assertTrue(connected)
        self.assertEqual(
            ("downloading", 50.0), (item["state"], item["progress"]["percent"])
        )
        folder = self.server.finish(PROCESSING)
        self.assertEqual("extracting", self.item()[0]["state"])
        self.server.finish()
        item, _ = self.item()
        self.assertEqual("completed", item["state"])
        self.assertTrue(item["import_ready"])
        self.assertEqual(f"/imports/{folder}", item["output_path"])
        self.assertEqual(204, self.native("DELETE", path)[0])
        self.assertEqual(404, self.native("GET", path)[0])

    def test_ddl_api_retry_outage_and_health(self):
        _, _, body = self.grab()
        path = f"/downloads/{body['download']['id']}"
        self.item()
        for link in self.server.queued["links"]:
            link["status"] = FAILED
        item, _ = self.item()
        self.assertEqual(("failed", True), (item["state"], item["retryable"]))
        self.assertEqual(202, self.native("POST", path + "/retry")[0])
        self.item()
        self.assertEqual("queued", self.item()[0]["state"])

        known, _ = self.item()
        self.server.outcomes = {"getCollectorData": "timeout"}
        self.assertEqual((known, False), self.item())
        status, _, body = self.native("DELETE", path)
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        self.assertIn("pyLoad", body["error"]["message"])
        for ready in (True, False):
            self.ready(ready)
            _, _, body = self.native("GET", "/health")
            self.assertEqual({"ok": ready}, body["checks"]["pyload"])

    def test_retry_survives_a_removal_that_pyload_finishes_later(self):
        for finished_by in ("retry", "poll", "delete"):
            with self.subTest(finished_by):
                _, _, body = self.grab()
                package_id = body["download"]["id"]
                path = f"/downloads/{package_id}"
                self.item()
                self.server.finish(FAILED)
                failed, _ = self.item()
                self.assertTrue(failed["retryable"])
                self.server.outcomes = {"deletePackages": 429}
                for _ in range(2):
                    status, _, body = self.native("POST", path + "/retry")
                    self.assertEqual(
                        (503, "removal_failed"), (status, body["error"]["code"])
                    )
                self.assertEqual("queued", self.item()[0]["state"])
                self.assertEqual(503, self.grab()[0])
                if finished_by == "delete":
                    # Deleting it meanwhile wins over keeping it for a retry.
                    self.assertEqual(503, self.native("DELETE", path)[0])
                    self.server.outcomes = {}
                    self.assertEqual(0, self.native("GET", "/downloads")[2]["total"])
                    self.assertEqual([], self.server.packages)
                    continue
                self.server.outcomes = {}
                if finished_by == "poll":
                    item, _ = self.item()
                    self.assertEqual([], self.server.packages)
                    self.assertEqual(
                        ("failed", True, failed["release_id"]),
                        (item["state"], item["retryable"], item["release_id"]),
                    )
                    self.assertEqual(
                        failed["error"]["message"], item["error"]["message"]
                    )
                self.assertEqual(202, self.native("POST", path + "/retry")[0])
                self.assertEqual("queued", self.item()[0]["state"])
                self.assertEqual(1, len({p["pid"] for p in self.server.packages}))
                self.assertIsNone(DataBase("failed").retrieve(package_id))
                self.assertEqual(204, self.native("DELETE", path)[0])
                self.assertEqual(0, self.native("GET", "/downloads")[2]["total"])

    def test_sab_api_keeps_the_job_after_switching_downloaders(self):
        package_id = "Quasarr_tv_" + "a" * 32
        self.assertTrue(
            submit_final_download_urls(shared_state, [_PLAIN], _TITLE, "", package_id)[
                "success"
            ]
        )
        self.config.save("backend", "jdownloader")
        with (
            patch.object(JDownloaderBackend, "remove", side_effect=AssertionError),
            patch.object(JDownloaderBackend, "submit", side_effect=AssertionError),
        ):
            self.assertTrue(
                submit_final_download_urls(
                    shared_state, [_PLAIN], _TITLE, "", package_id
                )["success"]
            )
            self.server.outcomes = {"getCollectorData": "timeout"}
            queue = self.sab("queue")["queue"]
            self.assertIn("pyload", queue["unavailable_backends"])
            self.assertEqual(package_id, queue["slots"][0]["nzo_id"])
            self.server.outcomes = {}
            self.sab("queue")
            self.server.finish()
            (slot,) = self.sab("history")["history"]["slots"]
            self.assertEqual(
                (package_id, "Completed"), (slot["nzo_id"], slot["status"])
            )
            self.assertTrue(slot["storage"].startswith("/imports/Quasarr-Example"))
            for _ in range(2):
                self.assertTrue(
                    self.sab("history", name="delete", value=package_id)["status"]
                )
        self.assertEqual([], self.server.packages)

    def test_retry_on_another_downloader_takes_over_the_id(self):
        package_id = "Quasarr_tv_" + "b" * 32
        request = DownloadRequest(package_id, _TITLE, (_PLAIN,))
        # Removed from Haul earlier, which leaves a receipt behind.
        with patch.object(
            haul, "owns", side_effect=lambda *_, include_removed=False: include_removed
        ):
            self.assertEqual("haul", owner_for_delete(shared_state, package_id))
            with patch.object(haul, "forget_receipt") as forget:
                self.assertEqual("accepted", submit(shared_state, request).status)
            forget.assert_called_once_with(shared_state, package_id)
            self.assertEqual("pyload", owner_for_delete(shared_state, package_id))

    def test_delete_prompts_follow_the_downloader_that_holds_the_package(self):
        owned = "Quasarr_tv_" + "c" * 32
        other = "Quasarr_tv_" + "d" * 32
        submit(shared_state, DownloadRequest(owned, _TITLE, (_PLAIN,)))
        setup_packages_routes(self.app)
        self.app.get("/captcha/delete/<package_id>", callback=confirm_delete)
        downloads = {
            "queue": [
                {"nzo_id": owned, "filename": "[Downloading] A", "cat": "tv"},
                {"nzo_id": other, "filename": "[Downloading] B", "cat": "tv"},
            ],
            "history": [
                {"nzo_id": "foreign", "name": "C", "category": "not_quasarr"},
            ],
        }

        def page(path):
            env = {}
            setup_testing_defaults(env)
            env["PATH_INFO"] = path
            return b"".join(self.app(env, lambda *_: None)).decode()

        for backend in ("pyload", "haul", "jdownloader"):
            self.config.save("backend", backend)
            with self.subTest(backend):
                for path in ("/packages/delete/", "/captcha/delete/"):
                    self.assertIn("script from the help page", page(path + owned))
                    self.assertNotIn("pyLoad", page(path + other))
                self.assertNotIn("&amp; Files", page("/packages/delete/" + owned))
                self.assertIn(
                    "Delete Package &amp; Files", page("/packages/delete/" + other)
                )
                with (
                    patch("quasarr.api.packages._downloads", return_value=downloads),
                    patch.object(
                        pyload.pyload_store, "jobs", wraps=pyload.pyload_store.jobs
                    ) as jobs,
                ):
                    html = page("/packages")
                jobs.assert_called_once()
                rows = [
                    json.loads(unescape(row))
                    for row in re.findall('data-package="([^"]+)"', html)
                ]
                self.assertEqual(
                    {owned: True, other: False, "foreign": False},
                    {row["id"]: row["inPyload"] for row in rows},
                )


if __name__ == "__main__":
    unittest.main()
