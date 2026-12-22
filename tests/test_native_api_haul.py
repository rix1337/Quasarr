"""The DDL API with Haul as the selected downloader."""

import tempfile
import threading
import unittest
from unittest.mock import patch

from bottle import Bottle
from test_haul_backend import _CONFIG, _LINK, _TITLE, _Haul
from test_native_api import call

from quasarr.api.native import downloads as native_downloads
from quasarr.api.native import setup_native_routes
from quasarr.api.native.releases import encode_release_id
from quasarr.downloads.backends import contains, submit
from quasarr.downloads.backends import haul as haul_backend
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.packages import get_packages
from quasarr.providers import jd_cache, shared_state
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

REFERENCE = {
    "source_key": "xx",
    "url": "https://source.invalid/release/1",
    "title": _TITLE,
    "size_mb": "1",
    "password": "",
    "imdb_id": None,
}


class NativeHaulTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                shared_state, "values", {"database": DataBase, "config": Config}
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        self.enterContext(patch.object(haul_backend, "_last_known", {}))
        self.enterContext(patch.object(jd_cache, "_last_known", {}))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        Config("Downloader").save_many(
            {"backend": "haul", **{"haul_" + k: v for k, v in _CONFIG.items()}}
        )
        Config("API").save("key", "synthetic-key")
        self.haul_ready(True)
        self.server = _Haul()
        self.enterContext(
            patch(
                "quasarr.downloads.backends.haul_http.requests.request",
                self.server.request,
            )
        )
        self.enterContext(
            patch("quasarr.api.native.get_download_sources", return_value={})
        )
        self.enterContext(
            patch("quasarr.api.native.download", side_effect=self.download)
        )
        self.enterContext(
            patch("quasarr.api.native.download_category_exists", return_value=True)
        )
        native_downloads.invalidate_snapshot()
        native_downloads._pending.clear()
        self.app = Bottle()
        setup_native_routes(self.app)

    def haul_ready(self, ready):
        shared_state.update(
            "haul_health",
            {"configured": True, "reachable": ready, "ready": ready, "reason": ""},
        )

    def download(self, *args, checked_package_id):
        self.submitted = submit(
            shared_state,
            DownloadRequest(checked_package_id, _TITLE, (_LINK,)),
        )
        return {
            "package_id": checked_package_id,
            "title": _TITLE,
            "success": True,
            "failed": not self.submitted,
        }

    def api(self, method, path, **kwargs):
        native_downloads.invalidate_snapshot()
        return call(
            self.app,
            method,
            "/api/v1" + path,
            headers={"X-Api-Key": "synthetic-key", "User-Agent": "Sonarr/4.0.0.0"},
            **kwargs,
        )

    def grab(self):
        return self.api(
            "POST",
            "/downloads",
            body={
                "release_id": encode_release_id(REFERENCE),
                "download_category": "tv",
            },
        )

    def item(self):
        _, _, body = self.api("GET", "/downloads")
        self.assertEqual(1, body["total"], body)
        return body["items"][0], body["downloader_connected"]

    def test_grab_progress_import_and_removal(self):
        status, _, body = self.grab()
        self.assertEqual((201, "queued"), (status, body["download"]["state"]))
        path = f"/downloads/{body['download']['id']}"
        self.assertEqual(200, self.grab()[0])
        self.assertEqual("queued", self.item()[0]["state"])

        self.server.download(status="downloading", loaded=6)
        item, connected = self.item()
        self.assertTrue(connected)
        self.assertEqual("downloading", item["state"])
        self.assertEqual(50.0, item["progress"]["percent"])

        self.server.download(name="Example.7z.001", extract="running")
        self.assertEqual("extracting", self.item()[0]["state"])

        self.server.download()
        item, _ = self.item()
        self.assertEqual("completed", item["state"])
        self.assertTrue(item["import_ready"])
        self.assertTrue(item["output_path"].startswith("/imports/Quasarr/"))

        self.assertEqual(204, self.api("DELETE", path)[0])
        self.assertEqual(404, self.api("GET", path)[0])
        self.assertEqual(1, sum(path == "links" for _, path, _ in self.server.calls))

    def test_failed_download_can_be_retried(self):
        _, _, body = self.grab()
        path = f"/downloads/{body['download']['id']}"
        self.server.download(status="failed", loaded=0)
        item, _ = self.item()
        self.assertEqual("failed", item["state"])
        self.assertEqual("download_failed", item["error"]["code"])
        self.assertTrue(item["retryable"])
        status, _, body = self.api("POST", path + "/retry")
        self.assertEqual((202, "queued"), (status, body["download"]["state"]))
        self.assertEqual("queued", self.item()[0]["state"])

    def test_outage_keeps_the_last_known_state_and_refuses_changes(self):
        _, _, body = self.grab()
        path = f"/downloads/{body['download']['id']}"
        self.server.download(status="downloading", loaded=6)
        known, _ = self.item()
        self.server.package_readable = False
        self.assertEqual((known, False), self.item())
        status, _, body = self.api("DELETE", path)
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        self.assertIn("Haul", body["error"]["message"])

    def test_haul_dropping_out_during_a_grab_is_not_a_failed_release(self):
        self.server.settings["autoExtract"] = False
        self.server.settings_writable = False
        status, _, body = self.grab()
        self.assertEqual("unavailable", self.submitted.status)
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        self.assertEqual([], DataBase("failed").retrieve_all_titles() or [])

    def test_regrab_during_outage_never_reuses_previous_import_path(self):
        _, _, body = self.grab()
        path = f"/downloads/{body['download']['id']}"
        self.server.download()
        self.assertEqual("completed", self.item()[0]["state"])
        self.assertEqual(204, self.api("DELETE", path)[0])
        self.assertEqual(201, self.grab()[0])
        self.server.package_readable = False
        self.assertEqual("queued", self.item()[0]["state"])

    def test_unavailable_owner_is_named_after_switching(self):
        _, _, body = self.grab()
        path = f"/downloads/{body['download']['id']}"
        Config("Downloader").save("backend", "pyload")
        self.server.package_readable = False
        status, _, body = self.api("DELETE", path)
        self.assertEqual(503, status)
        self.assertIn("Haul", body["error"]["message"])

    def test_unreachable_jdownloader_does_not_block_haul(self):
        Config("JDownloader").save_many(
            {"user": "user", "password": "password", "device": "device"}
        )
        shared_state.update("device", False)
        status, _, body = self.grab()
        self.assertEqual(201, status, body)
        # Its jobs may be missing from the answer, so clients must not drop any.
        self.assertFalse(self.item()[1])
        path = f"/downloads/{body['download']['id']}"
        self.assertEqual(204, self.api("DELETE", path)[0])

    def test_jdownloader_jobs_stay_in_the_queue_next_to_haul(self):
        with patch(
            "quasarr.downloads.backends.jdownloader.JDownloaderBackend.snapshot"
        ) as snapshot:
            snapshot.return_value.available = False
            snapshot.return_value.queue = snapshot.return_value.history = []
            snapshot.return_value.linkgrabber = None
            Config("JDownloader").save_many(
                {"user": "user", "password": "password", "device": "device"}
            )
            get_packages(shared_state)
        snapshot.assert_called_once_with(advance=True, last_known=True)

    def test_offline_jdownloader_still_holds_its_last_known_jobs(self):
        Config("JDownloader").save_many(
            {"user": "user", "password": "password", "device": "device"}
        )
        package_id = "Quasarr_tv_" + "c" * 32
        jd_cache._last_known.update(
            downloader_packages=[{"uuid": 1, "name": _TITLE}],
            downloader_links=[{"uuid": 2, "packageUUID": 1, "comment": package_id}],
        )
        shared_state.update("device", False)
        self.assertTrue(contains(shared_state, package_id))
        self.assertFalse(contains(shared_state, package_id[:-1] + "d"))
        self.assertEqual(
            [package_id],
            [row["nzo_id"] for row in get_packages(shared_state)["queue"]],
        )

    def test_console_reports_each_haul_step_once(self):
        with (
            patch("quasarr.downloads.backends.haul.info") as info,
            patch("quasarr.downloads.backends.haul.warn") as warn,
        ):
            _, _, body = self.grab()
            for status in ("downloading", "failed"):
                self.server.download(status=status, loaded=0)
                self.item()
                self.item()
            self.api("DELETE", f"/downloads/{body['download']['id']}")
        self.assertEqual(
            [
                f"Haul accepted <y>{_TITLE}</y>",
                f"Haul is downloading <y>{_TITLE}</y>",
                f"Removed package {body['download']['id']} from Haul",
            ],
            [call.args[0] for call in info.call_args_list],
        )
        self.assertEqual(
            [
                f"Haul could not download <y>{_TITLE}</y>: "
                "A required Haul download failed."
            ],
            [call.args[0] for call in warn.call_args_list],
        )

    def test_health_names_the_selected_downloader(self):
        for ready in (True, False):
            self.haul_ready(ready)
            _, _, body = self.api("GET", "/health")
            self.assertEqual({"ok": ready}, body["checks"]["haul"])
            self.assertNotIn("jdownloader", body["checks"])
        self.assertEqual("unavailable", body["status"])
        self.assertEqual(503, self.grab()[0])


if __name__ == "__main__":
    unittest.main()
