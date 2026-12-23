"""The queue, history and native API rows that self-hosted downloaders share."""

import unittest
from unittest.mock import patch

from quasarr.api.native import downloads
from quasarr.api.native.downloads import serialize_record
from quasarr.downloads.backends import job_rows
from quasarr.downloads.backends.job_rows import JobRows

_FAILURE = "A required download failed."


def _job(nonce="first"):
    return {
        "package_id": "Quasarr_movies_" + "0" * 32,
        "nonce": nonce,
        "title": "Example Release",
        "import_root": "",
        "done_dir": "/downloads",
        "target_dir": "Example",
        "finished_size": 12,
        "finished_archive": 0,
    }


class JobRowsTests(unittest.TestCase):
    def setUp(self):
        self.last_known = {}
        for module in (job_rows, downloads):
            self.enterContext(
                patch.object(
                    module,
                    "get_download_category_from_package_id",
                    return_value="movies",
                )
            )

    def rows(self, job):
        return JobRows([job], self.last_known, "Unavailable", lambda *_: None)

    def progress(self, rows):
        item = serialize_record(rows.records[0], {})
        progress = item["progress"]
        return (
            item["state"],
            progress["downloaded_bytes"],
            progress["total_bytes"],
            progress["percent"],
        )

    def test_failed_progress_uses_the_real_total_or_none(self):
        for total, percent in ((12, 50.0), (None, None)):
            with self.subTest(total=total):
                rows = self.rows(_job())
                rows.finish(_job(), 6, failure=_FAILURE, total=total)
                self.assertEqual(("failed", 6, total, percent), self.progress(rows))
                self.assertEqual(6, rows.history[0]["bytes"])

    def test_completed_job_stays_at_all_bytes(self):
        rows = self.rows(_job())
        rows.completed(_job())
        self.assertEqual(("completed", 12, 12, 100.0), self.progress(rows))

    def test_known_failure_stays_in_history_through_an_outage(self):
        rows = self.rows(_job())
        rows.finish(_job(), 6, True, _FAILURE, total=12)
        rows.remember()
        # A read of the other jobs may succeed meanwhile and must not forget it.
        for _ in range(2):
            outage = self.rows(_job())
            outage.unavailable(_job())
            self.assertEqual([], outage.queue)
            self.assertEqual(rows.history, outage.history)
            self.assertEqual(rows.records, outage.records)
            outage.remember()

    def test_outage_keeps_every_other_job_in_the_queue(self):
        rows = self.rows(_job())
        rows.finish(_job(), 6, failure=_FAILURE)
        rows.remember()
        running = _job("running")
        self.last_known["running"] = {**rows.records[0], "state": "downloading"}
        # A retry reuses the package ID and must not inherit the failure.
        for job in (_job("retry"), running):
            with self.subTest(nonce=job["nonce"]):
                outage = self.rows(job)
                outage.unavailable(job)
                self.assertEqual([], outage.history)
                self.assertIn("Unavailable", outage.queue[0]["filename"])


if __name__ == "__main__":
    unittest.main()
