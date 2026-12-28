import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from quasarr.downloads.backends import lifecycle
from quasarr.downloads.backends.contract import DownloadRequest, Snapshot
from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.downloads.packages import delete_package, get_packages
from quasarr.providers.myjd_api import RequestTimeoutException

PACKAGE_ID = "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef"
OTHER_ID = "Quasarr_tv_0123456789abcdef0123456789abcdef"


def _link(uuid, package_uuid, **fields):
    return {
        "uuid": uuid,
        "packageUUID": package_uuid,
        "name": "sample.mkv",
        "url": "https://mirror-a.invalid/file",
        "availability": "ONLINE",
        **fields,
    }


class JDownloaderBackendTests(unittest.TestCase):
    def setUp(self):
        category = patch(
            "quasarr.downloads.packages.get_download_category_from_package_id",
            return_value="tv",
        )
        category.start()
        self.addCleanup(category.stop)
        self.device = Mock()
        self.device.device_id = "fixture-device"
        self.device.linkgrabber.query_packages.return_value = []
        self.device.linkgrabber.query_links.return_value = []
        self.device.linkgrabber.is_collecting.return_value = False
        self.device.downloads.query_packages.return_value = []
        self.device.downloads.query_links.return_value = []
        self.device.extraction.get_archive_info.return_value = []
        self.state = SimpleNamespace(
            values={"device": self.device},
            get_device=lambda: self.device,
            run_device_request=lambda _, send, **__: send(self.device),
        )
        self.backend = JDownloaderBackend(self.state)

    def test_submit_preserves_encoded_links_and_jd_options(self):
        urls = ("https://mirror-a.invalid/file", "https://mirror-b.invalid/file")
        request = DownloadRequest(
            PACKAGE_ID, "Sample.Release", urls, "login", "archive"
        )
        self.device.linkgrabber.add_links.return_value = {"id": 123}

        self.assertEqual(self.backend.submit(request).status, "accepted")
        self.device.linkgrabber.add_links.assert_called_once_with(
            params=[
                {
                    "autostart": False,
                    "links": json.dumps(list(urls)),
                    "packageName": "Sample.Release",
                    "extractPassword": "archive",
                    "priority": "DEFAULT",
                    "downloadPassword": "login",
                    "destinationFolder": "Quasarr/<jd:packagename>",
                    "comment": PACKAGE_ID,
                    "overwritePackagizerRules": True,
                }
            ]
        )

    def test_collector_correlates_duplicate_titles_and_advances_one_owned_package(self):
        self.device.linkgrabber.query_packages.return_value = [
            {"uuid": 1, "name": "Sample.Release", "comment": "unrecognized"},
            {"uuid": 2, "name": "Sample.Release", "comment": OTHER_ID},
            {"uuid": 3, "name": "Manual.Release"},
        ]
        self.device.linkgrabber.query_links.return_value = [
            _link(22, 2, comment=OTHER_ID),
            _link(11, 1, comment=PACKAGE_ID),
            _link(12, 1, url="https://mirror-b.invalid/file", availability="OFFLINE"),
            _link(33, 3, comment="manual"),
        ]

        snapshot = self.backend.snapshot(advance=False)
        self.assertEqual(
            [row["nzo_id"] for row in snapshot.queue], [PACKAGE_ID, OTHER_ID, 3]
        )
        self.assertEqual(snapshot.queue[0]["filename"], "🔗 \u200dSample.Release")
        self.device.linkgrabber.cleanup.assert_not_called()
        self.device.linkgrabber.move_to_downloadlist.assert_not_called()
        self.device.linkgrabber.query_links.assert_called_once_with()

        with patch("quasarr.downloads.backends.jdownloader.time.monotonic") as clock:
            clock.return_value = 100
            self.backend.snapshot()
            self.device.linkgrabber.move_to_downloadlist.assert_not_called()
            self.device.linkgrabber.is_collecting.return_value = True
            clock.return_value = 110
            self.backend.snapshot()
            self.device.linkgrabber.is_collecting.return_value = False
            clock.return_value = 111
            self.backend.snapshot()
            clock.return_value = 125
            self.backend.snapshot()
            self.device.linkgrabber.move_to_downloadlist.assert_not_called()
            self.device.linkgrabber.cleanup.reset_mock()
            clock.return_value = 126
            self.backend.snapshot()

        self.device.linkgrabber.cleanup.assert_called_once_with(
            "DELETE_OFFLINE", "REMOVE_LINKS_ONLY", "SELECTED", [12], [1]
        )
        self.device.linkgrabber.move_to_downloadlist.assert_called_once_with(
            [11, 12], [1]
        )

    def test_removal_requires_successful_reads(self):
        identifier = {"uuid": 1, "name": "Sample.Release", "comment": PACKAGE_ID}
        for failure in (RequestTimeoutException("fixture"), None, {}):
            with self.subTest(failure=failure):
                query = self.device.downloads.query_packages
                query.reset_mock(side_effect=True, return_value=True)
                if isinstance(failure, Exception):
                    query.side_effect = failure
                else:
                    query.return_value = failure
                self.assertFalse(self.backend.remove(PACKAGE_ID, missing_ok=True))
                self.device.downloads.cleanup.assert_not_called()

        self.device.downloads.query_packages.side_effect = [[identifier], None, []]
        self.device.downloads.query_links.return_value = [_link(12, 1)]
        with patch("quasarr.downloads.backends.jdownloader.time.sleep") as sleep:
            self.assertTrue(self.backend.remove(PACKAGE_ID, delete_files=False))
        self.device.linkgrabber.cleanup.assert_called_once_with(
            "DELETE_ALL", "REMOVE_LINKS_ONLY", "SELECTED", [], [1]
        )
        self.device.downloads.cleanup.assert_called_once_with(
            "DELETE_ALL", "REMOVE_LINKS_ONLY", "SELECTED", [12], [1]
        )
        sleep.assert_called_once_with(0.5)

    def test_removal_trusts_the_package_lists_over_the_cleanup_answer(self):
        package = {"uuid": 1, "name": "Sample.Release", "comment": PACKAGE_ID}
        for answer in (False, RequestTimeoutException("fixture")):
            with self.subTest(answer=answer):
                self.device.downloads.query_packages.side_effect = [[package], []]
                self.device.downloads.cleanup.side_effect = [answer]
                self.assertTrue(self.backend.remove(PACKAGE_ID))

    def test_removal_does_not_depend_on_the_collecting_check(self):
        package = {"uuid": 1, "name": "Sample.Release", "comment": PACKAGE_ID}
        self.device.linkgrabber.is_collecting.side_effect = RequestTimeoutException(
            "fixture"
        )
        self.device.downloads.query_packages.side_effect = [[package], []]
        self.assertTrue(self.backend.remove(PACKAGE_ID))

    def test_one_unreadable_list_keeps_the_other_jobs_visible(self):
        self.device.linkgrabber.query_packages.side_effect = RequestTimeoutException(
            "fixture"
        )
        self.device.downloads.query_packages.return_value = [
            {"uuid": 1, "name": "Sample.Release", "comment": PACKAGE_ID}
        ]
        self.device.downloads.query_links.return_value = [_link(12, 1)]
        snapshot = self.backend.snapshot()
        self.assertEqual([PACKAGE_ID], [row["nzo_id"] for row in snapshot.queue])
        self.assertFalse(snapshot.available)

    def test_worker_checks_jdownloader_more_often_next_to_another_downloader(self):
        for mixed, selected, expected in (
            (False, True, lifecycle.JD_CHECK_INTERVAL),
            (True, True, lifecycle.HEALTH_INTERVAL),
            (True, False, lifecycle.HEALTH_INTERVAL),
        ):
            with (
                self.subTest(mixed=mixed, selected=selected),
                patch("quasarr.downloads.backends.mixed_mode", return_value=mixed),
            ):
                self.assertEqual(expected, lifecycle._jd_check_interval(selected))

    def _delete_by_title(self, packages, title, local=(), package_id=PACKAGE_ID):
        """Delete with JDownloader holding these packages. Return what it removed."""
        packages = list(packages)
        records = dict(local)
        table = Mock()
        table.retrieve_all_titles.side_effect = lambda: list(records.items())
        table.delete.side_effect = lambda key: records.pop(key, None)
        table.retrieve.side_effect = records.get
        failed = Mock()
        failed.retrieve_all_titles.return_value = []
        failed.retrieve.return_value = None
        self.state.get_db = lambda name: table if name == "protected" else failed
        downloads = self.device.downloads
        downloads.query_packages.side_effect = lambda *_: list(packages)
        downloads.query_links.return_value = [_link(12, 1)]
        removed = []

        def cleanup(*args):
            removed.extend(args[4])
            packages[:] = [p for p in packages if p["uuid"] not in args[4]]

        downloads.cleanup.side_effect = cleanup
        with patch(
            "quasarr.downloads.backends.owner_for_delete", return_value="jdownloader"
        ):
            deleted = delete_package(self.state, package_id, title)
        return deleted, removed, sorted(records)

    def test_package_that_lost_its_id_is_deleted_by_title(self):
        for name, title in (
            ("Sample.Release", "Sample.Release"),
            ("sample.release", " Sample.Release "),
            ("Sample.Release.2026", "Sample.Release"),
            ("Sample.Release", "Sample.Release.2026"),
        ):
            with self.subTest(name=name, title=title):
                packages = [
                    {"uuid": 1, "name": name},
                    {"uuid": 2, "name": "Other.Release"},
                ]
                self.assertEqual(
                    (True, [1], []), self._delete_by_title(packages, title)
                )

    def test_title_only_counts_when_no_package_has_the_id(self):
        same_title = {"uuid": 1, "name": "Sample.Release"}
        with_id = {"uuid": 2, "name": "Renamed", "comment": PACKAGE_ID}
        self.assertEqual(
            (True, [2], []),
            self._delete_by_title([same_title, with_id], "Sample.Release"),
        )
        for title in (None, "", "Unrelated"):
            with self.subTest(title=title):
                self.assertEqual(
                    (False, [], []), self._delete_by_title([same_title], title)
                )

    def test_local_record_is_found_by_title_too(self):
        record = {OTHER_ID: json.dumps({"title": "Sample.Release", "links": []})}
        self.assertEqual(
            (True, [], []), self._delete_by_title([], "Sample.Release", record)
        )
        # The ID in JDownloader outweighs the title of another record.
        with_id = {"uuid": 2, "name": "Renamed", "comment": PACKAGE_ID}
        self.assertEqual(
            (True, [2], [OTHER_ID]),
            self._delete_by_title([with_id], "Sample.Release", record),
        )

    def test_haul_row_suppresses_stale_local_and_same_id_jd_rows(self):
        state = Mock()
        state.values = {}
        state.get_db.return_value.retrieve_all_titles.side_effect = [
            [(PACKAGE_ID, json.dumps({"title": "Sample.Release", "links": []}))],
            [],
        ]
        jd = Mock()
        jd.snapshot.return_value = Snapshot(
            [], [{"nzo_id": PACKAGE_ID, "status": "Completed"}]
        )
        haul = Mock()
        haul.snapshot.return_value = Snapshot(
            [{"nzo_id": PACKAGE_ID}], [], available=False
        )
        with patch(
            "quasarr.downloads.backends.active_backends",
            return_value=[("jdownloader", jd), ("haul", haul)],
        ):
            result = get_packages(state)

        self.assertEqual(result["queue"], [{"nzo_id": PACKAGE_ID, "index": 0}])
        self.assertEqual(result["history"], [])
        self.assertEqual(result["unavailable_backends"], ["haul"])

    def test_existing_archive_waits_for_extraction_and_keeps_import_path(self):
        package = {
            "uuid": 1,
            "name": "Sample.Release",
            "bytesTotal": 1024,
            "bytesLoaded": 1024,
            "saveTo": "/downloads/Sample.Release",
        }
        link = _link(12, 1, name="sample.rar", finished=True, comment=PACKAGE_ID)
        self.device.downloads.query_packages.return_value = [package]
        self.device.downloads.query_links.return_value = [link]

        earlier = self.backend.snapshot(advance=False)
        self.assertEqual(earlier.history, [])
        self.assertTrue(earlier.queue[0]["is_archive"])

        link.update(extractionStatus="SUCCESSFUL", status="Extraction OK")
        later = self.backend.snapshot(advance=False)
        self.assertEqual(later.queue, [])
        row = later.history[0]
        self.assertEqual(
            (row["nzo_id"], row["status"], row["extraction_status"], row["storage"]),
            (PACKAGE_ID, "Completed", "SUCCESSFUL", package["saveTo"]),
        )

    def test_local_record_next_to_haul_stays_removable_without_jdownloader(self):
        self.enterContext(
            patch("quasarr.downloads.backends.mixed_mode", return_value=True)
        )
        self.state.values["device"] = False
        self.state.get_db = Mock()
        protected = Mock()
        failed = Mock()
        protected.retrieve_all_titles.return_value = [
            (PACKAGE_ID, json.dumps({"title": "Sample.Release", "links": []})),
        ]
        failed.retrieve_all_titles.return_value = []
        protected.retrieve.return_value = failed.retrieve.return_value = None
        self.state.get_db.side_effect = {"protected": protected, "failed": failed}.get

        with (
            patch(
                "quasarr.downloads.backends.active_backends",
                return_value=[("jdownloader", self.backend)],
            ),
            patch(
                "quasarr.downloads.backends.owner_for_delete",
                return_value="jdownloader",
            ),
        ):
            result = get_packages(self.state)
            self.assertTrue(delete_package(self.state, PACKAGE_ID))

        self.assertEqual(result["queue"][0]["nzo_id"], PACKAGE_ID)
        self.assertEqual(result["unavailable_backends"], ["jdownloader"])
        protected.delete.assert_called_once_with(PACKAGE_ID)
        failed.delete.assert_called_once_with(PACKAGE_ID)
