import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.downloads.packages.unextracted import UNEXTRACTED_ERROR

PACKAGE_ID = "Quasarr_movies_deadbeefdeadbeefdeadbeefdeadbeef"
MINUTE = 60


class UnextractedArchiveTests(unittest.TestCase):
    def setUp(self):
        category = patch(
            "quasarr.downloads.packages.get_download_category_from_package_id",
            return_value="movies",
        )
        category.start()
        self.addCleanup(category.stop)
        clock = patch("quasarr.downloads.packages.unextracted.time")
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.device = Mock()
        self.device.linkgrabber.query_packages.return_value = []
        self.device.linkgrabber.query_links.return_value = []
        self.device.linkgrabber.is_collecting.return_value = False
        self.device.extraction.get_archive_info.return_value = []
        self.state = SimpleNamespace(
            values={"device": self.device},
            get_device=lambda: self.device,
            run_device_request=lambda _, send, **__: send(self.device),
        )
        self.backend = JDownloaderBackend(self.state)
        self.package = {
            "uuid": 1,
            "name": "Sample.Release",
            "comment": PACKAGE_ID,
            "bytesTotal": 200,
            "bytesLoaded": 200,
        }
        # Two mirrors that name the parts of one archive differently
        self.links = [
            self._link(11, "sample-release.part1.rar"),
            self._link(12, "Sample.Release.part2.rar"),
        ]
        self.device.downloads.query_packages.return_value = [self.package]
        self.device.downloads.query_links.return_value = self.links

    @staticmethod
    def _link(uuid, name, package_uuid=1, **fields):
        return {
            "uuid": uuid,
            "packageUUID": package_uuid,
            "name": name,
            "url": "https://mirror-a.invalid/file",
            "finished": True,
            "status": "Finished",
            **fields,
        }

    def _poll(self, *minutes, **options):
        """The failure per poll, or None while the package is in the queue."""
        results = []
        for minute in minutes:
            self.clock.monotonic.return_value = 5000 + minute * MINUTE
            snapshot = self.backend.snapshot(**options)
            rows = snapshot.queue + snapshot.history
            self.assertEqual(len(rows), 1)
            results.append(rows[0].get("fail_message"))
        return results

    def test_archive_without_extraction_fails_and_stays_failed(self):
        self.assertEqual(self._poll(0, 10, 20, 29), [None] * 4)
        self.assertEqual(self._poll(30, 40), [UNEXTRACTED_ERROR] * 2)
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Failed")

    def test_wait_is_shared_between_workers(self):
        self._poll(0, 10, 20)
        self.backend = JDownloaderBackend(self.state)
        self.assertEqual(self._poll(30), [UNEXTRACTED_ERROR])

    def test_archives_that_can_still_finish_stay_in_the_queue(self):
        cases = {
            "part still downloading": {"finished": False},
            "part without state while bytes are missing": {"finished": None},
            "part extracted": {"extractionStatus": "SUCCESSFUL"},
            "part extracted, status text only": {"status": "Extraction OK"},
            "extraction running": {"extractionStatus": "RUNNING"},
        }
        for name, fields in cases.items():
            with self.subTest(name):
                self.state.values.pop("unextracted_archives", None)
                self.package["bytesLoaded"] = 100 if "bytes" in name else 200
                self.links[1] = self._link(12, "Sample.Release.part2.rar", **fields)
                self.assertEqual(self._poll(0, 10, 20, 30, 40), [None] * 5)

    def test_unneeded_recovery_volume_does_not_hide_the_failure(self):
        self.links.append(self._link(13, "sample-release.part1.rev", finished=None))
        self.assertEqual(self._poll(0, 10, 20, 30)[-1], UNEXTRACTED_ERROR)

    def test_extraction_of_another_package_restarts_the_wait(self):
        self._poll(0, 10)
        other = self._link(21, "other.rar", 2, extractionStatus="RUNNING")
        self.links.append(other)
        self._poll(20)
        self.links.remove(other)
        self.assertEqual(self._poll(30, 40, 50), [None] * 3)
        self.assertEqual(self._poll(60), [UNEXTRACTED_ERROR])

    def test_only_observed_time_counts(self):
        self.assertEqual(self._poll(0, 10, 60, 70, 80), [None] * 5)
        self.assertEqual(self._poll(90), [UNEXTRACTED_ERROR])

    def test_removed_package_is_forgotten(self):
        self._poll(0)
        self.device.downloads.query_packages.return_value = [
            {**self.package, "uuid": 3}
        ]
        self.device.downloads.query_links.return_value = [
            self._link(31, "sample.rar", 3)
        ]
        self._poll(10)
        self.assertEqual(list(self.state.values["unextracted_archives"]), [3])

    def test_other_packages_keep_their_status(self):
        for name, change in (
            ("not from Quasarr", lambda: self.package.update(comment="manual")),
            ("not an archive", self._plain_files),
        ):
            with self.subTest(name):
                change()
                self.assertFalse(any(self._poll(0, 10, 20, 30, 40)))

    def _plain_files(self):
        self.package["comment"] = PACKAGE_ID
        self.links[:] = [self._link(11, "sample.mkv")]

    def test_reads_that_change_nothing_do_not_count(self):
        self.assertEqual(self._poll(0, 10, 20, 30, advance=False), [None] * 4)
        self.assertNotIn("unextracted_archives", self.state.values)


if __name__ == "__main__":
    unittest.main()
