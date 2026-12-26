"""The DDL API with Haul as the selected downloader."""

import json
import re
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from bottle import Bottle
from test_haul_backend import _CONFIG, _LINK, _TITLE, _Haul
from test_native_api import call

from quasarr.api.native import downloads as native_downloads
from quasarr.api.native import setup_native_routes
from quasarr.api.native.releases import encode_release_id
from quasarr.downloads import download
from quasarr.downloads.backends import contains, submit
from quasarr.downloads.backends import haul as haul_backend
from quasarr.downloads.backends.contract import DownloadRequest, Submission
from quasarr.downloads.packages import delete_package, get_packages
from quasarr.i18n import LogMessage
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
        self.assertTrue(item["output_path"].startswith("/completed/Quasarr/"))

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
        self.server.settings["extractors"] = []
        status, _, body = self.grab()
        self.assertEqual("unavailable", self.submitted.status)
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        self.assertEqual([], DataBase("failed").retrieve_all_titles() or [])

    def test_real_download_answers_503_when_haul_drops_out(self):
        source = MagicMock(spec=["get_download_links"])
        self.server.settings["extractors"] = []
        for links in (
            [[_LINK, "test"]],
            [["https://crypter.invalid/container/synthetic", "hide"]],
        ):
            source.get_download_links.return_value = {"links": links}
            with (
                self.subTest(links),
                patch("quasarr.api.native.download", download),
                patch(
                    "quasarr.downloads.get_download_sources",
                    return_value={REFERENCE["source_key"]: source},
                ),
                patch.dict(
                    "quasarr.downloads.AUTO_DECRYPT_PATTERNS",
                    {"hide": re.compile(r"crypter\.invalid")},
                ),
                patch("quasarr.downloads.clear_hostname_issue"),
                patch(
                    "quasarr.downloads.filter_offline_links",
                    side_effect=lambda links, **_: links,
                ),
                patch(
                    "quasarr.downloads.decrypt_links_if_hide",
                    return_value={"status": "success", "results": [_LINK]},
                ),
            ):
                status, _, body = self.grab()
            self.assertEqual(
                (503, "downloader_unavailable"), (status, body["error"]["code"])
            )
            for table in ("failed", "protected"):
                self.assertFalse(DataBase(table).retrieve_all_titles())

    def test_grab_without_an_id_is_never_reported_as_started(self):
        # A removal can start after the grab checked for one.
        for transient, expected in (
            (True, (503, "removal_failed")),
            (False, (502, "download_not_started")),
        ):
            result = {"success": False, "transient": transient, "package_id": None}
            with (
                self.subTest(transient),
                patch("quasarr.api.native.download", return_value=result),
            ):
                status, _, body = self.grab()
                self.assertEqual(expected, (status, body["error"]["code"]))
                self.assertEqual({}, native_downloads._pending)
                self.assertFalse(DataBase("failed").retrieve_all_titles())

    def test_grab_during_a_busy_browser_can_be_repeated(self):
        reason = LogMessage("Synthetic busy browser")
        result = {
            "success": False,
            "transient": True,
            "browser_busy": True,
            "package_id": None,
            "reason": reason,
        }
        with patch("quasarr.api.native.download", return_value=result):
            status, _, body = self.grab()
        self.assertEqual((503, "browser_busy"), (status, body["error"]["code"]))
        self.assertEqual(reason, body["error"]["message"])
        self.assertFalse(DataBase("failed").retrieve_all_titles())
        self.assertIn(self.grab()[0], (200, 201))

    def test_removal_starting_during_a_real_grab_answers_503(self):
        package_id = self.grab()[2]["download"]["id"]
        path = f"/downloads/{package_id}"
        self.assertEqual(204, self.api("DELETE", path)[0])
        source = MagicMock(spec=["get_download_links"])

        def removed_meanwhile(*_, **__):
            submit(shared_state, DownloadRequest(package_id, _TITLE, (_LINK,)))
            self.server.download(extract="running")
            self.assertFalse(delete_package(shared_state, package_id))
            return {"links": [[_LINK, "test"]]}

        source.get_download_links.side_effect = removed_meanwhile
        retry = lambda: self.api("POST", path + "/retry")  # noqa: E731
        for start in (self.grab, retry):
            with (
                self.subTest(start),
                patch("quasarr.api.native.download", download),
                patch(
                    "quasarr.downloads.get_download_sources",
                    return_value={REFERENCE["source_key"]: source},
                ),
                patch("quasarr.downloads.clear_hostname_issue"),
                patch(
                    "quasarr.downloads.filter_offline_links",
                    side_effect=lambda links, **_: links,
                ),
                patch(
                    "quasarr.api.native._expected_package_id", return_value=package_id
                ),
                patch(
                    "quasarr.downloads.generate_deterministic_package_id",
                    return_value=package_id,
                ),
            ):
                if start is retry:
                    self.local_row("failed", package_id)
                status, _, body = start()
            self.assertEqual((503, "removal_failed"), (status, body["error"]["code"]))
            self.assertEqual({"id": package_id}, body["error"]["details"])
            self.server.packages[0]["extract"] = None
            _, _, body = self.api("GET", "/downloads")
            self.assertEqual([], self.server.packages)
            # Only a retry had a failed download to keep.
            self.assertEqual(
                [("failed", True)] if start is retry else [],
                [(item["state"], item["retryable"]) for item in body["items"]],
            )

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

    def offline_jdownloader(self):
        Config("JDownloader").save_many(
            {"user": "user", "password": "password", "device": "device"}
        )
        shared_state.update("device", False)

    def local_row(self, table, package_id="Quasarr_tv_" + "e" * 32):
        data = {"title": _TITLE, "links": [], "error": "No links"}
        DataBase(table).update_store(package_id, json.dumps(data))
        native_downloads.store_origin(
            package_id, encode_release_id(REFERENCE), REFERENCE, "tv", "Sonarr/4.0.0.0"
        )
        return package_id

    def test_offline_jdownloader_does_not_block_records_only_quasarr_has(self):
        self.offline_jdownloader()
        for table in ("failed", "protected"):
            with self.subTest(table):
                package_id = self.local_row(table)
                status = self.api("DELETE", f"/downloads/{package_id}")[0]
                self.assertEqual(204, status)
                self.assertIsNone(DataBase(table).retrieve(package_id))
                self.assertIsNone(native_downloads.get_origin(package_id))
        package_id = self.grab()[2]["download"]["id"]
        self.assertEqual(204, self.api("DELETE", f"/downloads/{package_id}")[0])
        self.local_row("failed", package_id)
        status, _, body = self.api("POST", f"/downloads/{package_id}/retry")
        self.assertEqual((202, package_id), (status, body["download"]["id"]))
        self.assertEqual(1, len(self.server.collector))
        self.assertIsNone(DataBase("failed").retrieve(package_id))

    def test_retry_without_an_earlier_job_ignores_an_offline_jdownloader(self):
        package_id = self.grab()[2]["download"]["id"]
        self.assertEqual(204, self.api("DELETE", f"/downloads/{package_id}")[0])
        haul_backend.forget_receipt(shared_state, package_id)
        self.offline_jdownloader()
        self.local_row("failed", package_id)
        self.assertEqual(202, self.api("POST", f"/downloads/{package_id}/retry")[0])
        self.assertEqual(1, len(self.server.collector))

    def test_offline_jdownloader_still_guards_what_it_may_hold(self):
        self.offline_jdownloader()
        package_id = self.local_row("protected")

        def refused():
            for method, path in (("DELETE", ""), ("POST", "/retry")):
                status, _, body = self.api(method, f"/downloads/{package_id}{path}")
                self.assertEqual(
                    (503, "downloader_unavailable"), (status, body["error"]["code"])
                )
                self.assertIn("JDownloader", body["error"]["message"])

        # It last reported the package, so the local row is not the only trace.
        jd_cache._last_known.update(
            downloader_packages=[{"uuid": 1, "name": _TITLE}],
            downloader_links=[{"uuid": 2, "packageUUID": 1, "comment": package_id}],
        )
        refused()
        jd_cache._last_known.clear()
        # Its links are on their way to JDownloader right now.
        with patch(
            "quasarr.api.native.existing_submission", return_value=Submission("unknown")
        ):
            refused()
        DataBase("protected").delete(package_id)
        # A retry in JDownloader failed, but its links may have got through.
        native_downloads.restore_failure(
            package_id, None, _TITLE, "No links", "jdownloader"
        )
        refused()
        self.assertIsNotNone(DataBase("failed").retrieve(package_id))
        native_downloads.restore_failure(package_id, None, _TITLE, "No links", "haul")
        # With JDownloader selected, its outage blocks changes as before.
        Config("Downloader").save("backend", "jdownloader")
        self.assertEqual(503, self.api("DELETE", f"/downloads/{package_id}")[0])
        Config("Downloader").save("backend", "haul")
        self.assertEqual(204, self.api("DELETE", f"/downloads/{package_id}")[0])

    def test_retry_survives_a_removal_that_haul_finishes_later(self):
        package_id = self.grab()[2]["download"]["id"]
        path = f"/downloads/{package_id}"
        self.server.download(status="failed", loaded=0, extract="running")
        self.server.packages[0]["status"] = "failed"
        failed, _ = self.item()
        self.assertTrue(failed["retryable"])
        for _ in range(2):
            status, _, body = self.api("POST", path + "/retry")
            self.assertEqual((503, "removal_failed"), (status, body["error"]["code"]))
        self.server.packages[0]["extract"] = None
        item, _ = self.item()
        self.assertEqual([], self.server.packages)
        self.assertEqual(
            ("failed", True, failed["error"]["message"], failed["release_id"]),
            (
                item["state"],
                item["retryable"],
                item["error"]["message"],
                item["release_id"],
            ),
        )
        self.assertEqual(202, self.api("POST", path + "/retry")[0])
        self.assertEqual("queued", self.item()[0]["state"])
        self.assertEqual(1, len(self.server.collector))
        self.assertEqual(2, sum(path == "links" for _, path, _ in self.server.calls))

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

    @patch("quasarr.i18n._catalog", lambda: {})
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
