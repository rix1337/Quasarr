"""Rows of one request share one read of the download categories."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from quasarr.api.companion import select_helper_package
from quasarr.api.native import downloads as native_downloads
from quasarr.constants import DOWNLOAD_CATEGORIES
from quasarr.downloads.backends.job_rows import JobRows
from quasarr.downloads.packages import get_packages
from quasarr.providers import shared_state
from quasarr.storage.categories import (
    add_download_category,
    delete_download_category,
    get_download_categories,
    update_download_category_mirrors,
)
from quasarr.storage.sqlite_database import DataBase


def _package_id(index, category=None):
    return f"Quasarr_{category or ('tv', 'movies')[index % 2]}_{index:032x}"


class CategoryLookupTests(unittest.TestCase):
    def setUp(self):
        tmpdir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.object(
                shared_state,
                "values",
                {"dbfile": os.path.join(tmpdir, "Quasarr.db"), "database": DataBase},
            )
        )
        self.enterContext(
            patch(
                "quasarr.downloads.backends.active_backend", return_value=(None, None)
            )
        )
        self.enterContext(patch.dict(native_downloads._pending, clear=True))
        native_downloads.invalidate_snapshot()
        self.addCleanup(native_downloads.invalidate_snapshot)
        get_download_categories()
        self.protected = DataBase("protected")
        self.addCleanup(self.protected._conn.close)
        self.ids = []

    def fill(self, count, category=None):
        for index in range(len(self.ids), count):
            self.ids.append(_package_id(index, category))
            self.protected.store(
                self.ids[-1],
                json.dumps(
                    {
                        "title": f"Example.Release.{index}",
                        "links": [
                            ["https://a.invalid/1", "ddownload"],
                            ["https://b.invalid/2", "rapidgator"],
                        ],
                        "size_mb": 1,
                        "password": "",
                    }
                ),
            )

    def queue(self):
        return {
            row["nzo_id"]: row["cat"] for row in get_packages(shared_state)["queue"]
        }

    def native(self):
        items, _ = native_downloads.downloads_snapshot(max_age=0)
        return {item["id"]: item["category"] for item in items}

    def jobs(self):
        jobs = [
            {
                "package_id": package_id,
                "nonce": package_id,
                "title": "Example Release",
                "done_dir": "/downloads",
                "target_dir": "Example",
                "finished_size": 12,
                "finished_archive": 0,
            }
            for package_id in self.ids
        ]
        rows = JobRows(jobs, {}, "Unavailable", lambda *_: None)
        for job in jobs:
            rows.wait(job, "Queued")
            rows.unavailable(job)
            rows.completed(job)
        found = {row["nzo_id"]: row["cat"] for row in rows.queue}
        self.assertEqual(
            found, {row["nzo_id"]: row["category"] for row in rows.history}
        )
        return found

    def helper(self):
        # Nothing matches, so the scan reaches every package.
        self.assertIsNone(
            select_helper_package(
                self.protected.retrieve_all_titles() or [], ["nomatch.invalid"]
            )
        )

    def opens(self, read):
        opened = []
        original = DataBase.__init__

        def counted(db, table):
            opened.append(table)
            original(db, table)

        with patch.object(DataBase, "__init__", counted):
            read()
        return opened

    def test_database_opens_do_not_grow_with_the_rows(self):
        # The helper also reads the mirrors of each of the two categories.
        paths = {self.queue: 1, self.native: 1, self.jobs: 1, self.helper: 3}
        self.fill(2)
        few = {read: self.opens(read) for read in paths}
        self.fill(100)
        for read, expected in paths.items():
            with self.subTest(path=read.__name__):
                many = self.opens(read)
                self.assertEqual(few[read], many)
                self.assertEqual(expected, many.count("categories_download"))

    def test_nothing_is_read_without_rows(self):
        for read in (self.queue, self.native, self.jobs, self.helper):
            with self.subTest(path=read.__name__):
                self.assertNotIn("categories_download", self.opens(read))

    def test_category_changes_show_up_in_the_next_request(self):
        self.fill(2, "custom")
        for read in (self.queue, self.native, self.jobs):
            with self.subTest(path=read.__name__):
                self.assertEqual({"not_quasarr"}, set(read().values()))
                self.assertTrue(add_download_category("custom")[0])
                self.assertEqual({"custom"}, set(read().values()))
                self.assertTrue(delete_download_category("custom")[0])
                self.assertEqual({"not_quasarr"}, set(read().values()))

    def test_mirror_order_follows_each_category_and_its_changes(self):
        self.fill(2)
        packages = self.protected.retrieve_all_titles()
        tv = [package for package in packages if "_tv_" in package[0]]
        movies = [package for package in packages if "_movies_" in package[0]]

        def first_mirror(rows):
            return select_helper_package(rows, [])[2][0][1]

        update_download_category_mirrors("tv", ["DDownload"])
        self.assertEqual("ddownload", first_mirror(tv))
        self.assertEqual("rapidgator", first_mirror(movies))
        update_download_category_mirrors("tv", ["Rapidgator"])
        self.assertEqual("rapidgator", first_mirror(tv))

    def test_missing_defaults_are_still_restored(self):
        self.fill(2)
        categories = DataBase("categories_download")
        self.addCleanup(categories._conn.close)
        for read in (self.queue, self.native, self.jobs, self.helper):
            with self.subTest(path=read.__name__):
                categories.delete("tv")
                read()
                self.assertEqual(sorted(DOWNLOAD_CATEGORIES), get_download_categories())


if __name__ == "__main__":
    unittest.main()
