"""One download that JDownloader spread over several packages."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from quasarr.downloads.backends.jdownloader import JDownloaderBackend

PACKAGE_ID = "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef"
OTHER_ID = "Quasarr_tv_0123456789abcdef0123456789abcdef"


def _package(uuid, total, loaded, comment=PACKAGE_ID, **fields):
    return {
        "uuid": uuid,
        "name": "Sample.Release",
        "comment": comment,
        "bytesTotal": total,
        "bytesLoaded": loaded,
        "saveTo": "/downloads/Sample.Release",
        **fields,
    }


def _link(uuid, package_uuid, name="sample.mkv", mirror="mirror-a", **fields):
    return {
        "uuid": uuid,
        "packageUUID": package_uuid,
        "name": name,
        "url": f"https://{mirror}.invalid/{uuid}",
        **fields,
    }


class SplitPackageTests(unittest.TestCase):
    def setUp(self):
        category = patch(
            "quasarr.downloads.packages.get_download_category_from_package_id",
            return_value="tv",
        )
        category.start()
        self.addCleanup(category.stop)
        self.device = Mock()
        self.device.linkgrabber.is_collecting.return_value = False
        self.device.extraction.get_archive_info.return_value = []
        self._lists()
        self.backend = JDownloaderBackend(
            SimpleNamespace(
                values={"device": self.device}, get_device=lambda: self.device
            )
        )

    def _lists(self, packages=(), links=(), grabber_packages=(), grabber_links=()):
        self.device.downloads.query_packages.return_value = list(packages)
        self.device.downloads.query_links.return_value = list(links)
        self.device.linkgrabber.query_packages.return_value = list(grabber_packages)
        self.device.linkgrabber.query_links.return_value = list(grabber_links)

    def _only_row(self, section, advance=False):
        snapshot = self.backend.snapshot(advance=advance)
        rows = {"queue": snapshot.queue, "history": snapshot.history}
        self.assertEqual({k: len(v) for k, v in rows.items() if v}, {section: 1})
        self.assertEqual(len(snapshot.records), 1)
        self.assertEqual(rows[section][0]["nzo_id"], PACKAGE_ID)
        return rows[section][0]

    def test_finished_part_does_not_complete_a_running_download(self):
        self._lists(
            [_package(1, 900, 500, eta=60), _package(2, 100, 100)],
            [_link(11, 1), _link(21, 2, finished=True)],
        )

        row = self._only_row("queue")
        self.assertEqual((row["bytes"], row["percentage"]), (1000, 60))
        self.assertEqual((row["phase"], row["timeleft"]), ("Downloading", "00:01:00"))

    def test_download_completes_once_all_parts_are_finished(self):
        self._lists(
            [_package(1, 900, 900), _package(2, 100, 100)],
            [_link(11, 1, finished=True), _link(21, 2, finished=True)],
        )

        row = self._only_row("history")
        self.assertEqual((row["status"], row["bytes"]), ("Completed", 1000))
        self.assertEqual(row["storage"], "/downloads/Sample.Release")

    def test_archive_waits_for_the_extraction_of_all_parts(self):
        packages = [_package(1, 900, 900), _package(2, 100, 100)]
        done = {"finished": True, "status": "Extraction OK"}
        waiting = {"finished": True, "status": "Finished"}
        for second, section in ((waiting, "queue"), (done, "history")):
            with self.subTest(section=section):
                self._lists(
                    packages,
                    [
                        _link(11, 1, "sample.part1.rar", **done),
                        _link(21, 2, "sample.part2.rar", **second),
                    ],
                )
                row = self._only_row(section)
                self.assertTrue(row["is_archive"])
        self.assertTrue(row["extraction_ok"])

    def test_part_still_in_the_linkgrabber_keeps_the_download_open(self):
        self._lists(
            [_package(1, 900, 900)],
            [_link(11, 1, finished=True)],
            [_package(2, 100, 0)],
            [_link(21, 2, availability="ONLINE", comment=PACKAGE_ID)],
        )

        self.assertEqual(self._only_row("queue")["phase"], "Linkgrabber")

        self._only_row("queue", advance=True)
        self.device.linkgrabber.move_to_downloadlist.assert_called_once_with([21], [2])

    def test_package_moving_between_the_lists_counts_once(self):
        self._lists(
            [_package(1, 900, 300, eta=60)],
            [_link(11, 1)],
            [_package(1, 900, 0)],
            [_link(11, 1, availability="ONLINE")],
        )

        row = self._only_row("queue")
        self.assertEqual((row["bytes"], row["percentage"]), (900, 33))
        self.assertEqual(row["type"], "downloader")

    def test_dead_part_fails_the_download_without_another_mirror(self):
        self._lists(
            [_package(1, 900, 500, eta=60), _package(2, 100, 0)],
            [_link(11, 1), _link(21, 2, statusIconKey="false")],
        )

        row = self._only_row("history", advance=True)
        self.assertEqual(row["status"], "Failed")
        self.assertEqual(row["fail_message"], "File error in package")
        self.device.downloads.remove_links.assert_not_called()

    def test_dead_part_is_dropped_when_another_mirror_has_the_download(self):
        self._lists(
            [_package(1, 900, 500, eta=60), _package(2, 100, 0)],
            [_link(11, 1), _link(21, 2, mirror="mirror-b", statusIconKey="false")],
        )

        self._only_row("queue", advance=True)
        self.device.downloads.remove_links.assert_called_once_with([21], [])

    def test_removal_reaches_every_part(self):
        self._lists(
            [_package(1, 900, 500, eta=60), _package(2, 100, 100)],
            [_link(11, 1), _link(21, 2, finished=True)],
        )

        def cleanup(*args):
            query = self.device.downloads.query_packages
            query.return_value = [
                package
                for package in query.return_value
                if package["uuid"] not in args[-1]
            ]

        self.device.downloads.cleanup.side_effect = cleanup

        self.assertTrue(self.backend.remove(PACKAGE_ID))
        self.assertEqual(self.device.downloads.query_packages.return_value, [])

    def test_other_downloads_with_the_same_title_stay_apart(self):
        self._lists(
            [
                _package(1, 900, 500, eta=60),
                _package(2, 100, 100, comment=OTHER_ID),
                _package(3, 50, 0, comment="manual"),
                _package(4, 60, 0, comment=None),
            ],
            [_link(11, 1), _link(21, 2, finished=True), _link(31, 3), _link(41, 4)],
        )

        snapshot = self.backend.snapshot(advance=False)
        self.assertEqual([row["nzo_id"] for row in snapshot.queue], [PACKAGE_ID, 3, 4])
        self.assertEqual([row["nzo_id"] for row in snapshot.history], [OTHER_ID])


if __name__ == "__main__":
    unittest.main()
