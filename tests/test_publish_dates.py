import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from quasarr.providers import shared_state
from quasarr.storage.publish_dates import TTL_SECONDS, fallback_date


class PublishDateCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_values = shared_state.values
        shared_state.values = {"dbfile": os.path.join(self.tmp.name, "db.sqlite")}

    def tearDown(self):
        shared_state.values = self.old_values
        self.tmp.cleanup()

    def test_persists_stable_timestamp_and_scopes_by_source(self):
        first = fallback_date("aa", "synthetic-release", candidate="date-a")
        second = fallback_date("aa", "synthetic-release", candidate="date-b")
        other = fallback_date("bb", "synthetic-release", candidate="date-c")
        self.assertEqual("date-a", first)
        self.assertEqual(first, second)
        self.assertEqual("date-c", other)
        db = sqlite3.connect(shared_state.values["dbfile"])
        try:
            rows = db.execute(
                "SELECT key, published, seen FROM fallback_publish_dates"
            ).fetchall()
        finally:
            db.close()
        self.assertEqual(2, len(rows))
        self.assertNotIn("synthetic-release", repr(rows))

    def test_expired_entry_gets_new_date(self):
        with patch("quasarr.storage.publish_dates.time.time", return_value=1000):
            self.assertEqual("old", fallback_date("aa", "release", candidate="old"))
        with patch(
            "quasarr.storage.publish_dates.time.time",
            return_value=1000 + TTL_SECONDS + 1,
        ):
            self.assertEqual("new", fallback_date("aa", "release", candidate="new"))

    def test_format_candidate_is_preserved(self):
        self.assertEqual(
            "Mon, 02 Nov 2026 03:04:05 +0000",
            fallback_date(
                "aa", "release", now=datetime(2026, 11, 2, 3, 4, 5, tzinfo=timezone.utc)
            ),
        )
