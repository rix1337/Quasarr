# -*- coding: utf-8 -*-

import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import patch

from quasarr.providers import shared_state
from quasarr.providers.hostname_issues import record_configured_hostnames
from quasarr.providers.statistics import HISTORY_DAYS, LEGACY_KEYS, StatsHelper
from quasarr.storage import custom_sources
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

TODAY = date(2030, 5, 20)


class Clock(date):
    current = TODAY

    @classmethod
    def today(cls):
        return cls.current


class StatisticsWriteTests(unittest.TestCase):
    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.dbfile = os.path.join(tmpdir.name, "Quasarr.db")
        old_values, old_lock = shared_state.values, shared_state.lock
        self.addCleanup(setattr, shared_state, "values", old_values)
        self.addCleanup(setattr, shared_state, "lock", old_lock)
        shared_state.values = {
            "dbfile": self.dbfile,
            "configfile": os.path.join(tmpdir.name, "Quasarr.ini"),
            "database": DataBase,
        }
        shared_state.lock = None
        Clock.current = TODAY
        for module in ("hostname_issues", "statistics"):
            clock = patch(f"quasarr.providers.{module}.date", Clock)
            clock.start()
            self.addCleanup(clock.stop)
        self.save_sites(dd="dd.invalid", nx="nx.invalid", sf="sf.invalid")
        for table in ("statistics", "custom_sources", "hostname_issues"):
            DataBase(table)

    def save_sites(self, **sites):
        Config("Hostnames").save_many(sites)

    def view(self):
        return StatsHelper(shared_state).get_history()

    def rows(self):
        with closing(sqlite3.connect(self.dbfile)) as conn:
            return sorted(conn.execute("SELECT key, value FROM statistics"))

    def add_rows(self, rows):
        with closing(sqlite3.connect(self.dbfile)) as conn:
            conn.executemany("INSERT INTO statistics VALUES (?, ?)", rows)
            conn.commit()

    def commits(self):
        """SQLite's file change counter: one step per commit that wrote."""
        with open(self.dbfile, "rb") as handle:
            handle.seek(24)
            return int.from_bytes(handle.read(4), "big")

    def commits_during(self, action):
        before = self.commits()
        action()
        return self.commits() - before

    @staticmethod
    def day_rows(day, count, *names):
        return [
            *((f"hostkeys:{day}:{name}", "1") for name in ("_", *names)),
            (f"hosts:{day}:n", str(count)),
            (f"pruned:{day}", "1"),
        ]

    def test_second_view_writes_nothing_and_shows_the_same(self):
        first = self.view()
        self.assertEqual(self.rows(), self.day_rows(TODAY, 3, "dd", "nx", "sf"))
        self.assertEqual(first["hosts"][-1], 3)
        self.assertEqual(first["configured"][-1], ["DD", "NX", "SF"])

        self.assertEqual(self.commits_during(self.view), 0)
        self.assertEqual(self.view(), first)

    def test_changed_sites_are_written_once(self):
        self.view()
        self.save_sites(wd="wd.invalid")
        self.assertEqual(self.commits_during(self.view), 2)
        self.assertEqual(self.rows(), self.day_rows(TODAY, 4, "dd", "nx", "sf", "wd"))
        self.assertEqual(self.commits_during(self.view), 0)

        # a site removed today was still set up today: only the count drops
        self.save_sites(wd="")
        self.assertEqual(self.commits_during(self.view), 1)
        self.assertEqual(self.rows(), self.day_rows(TODAY, 3, "dd", "nx", "sf", "wd"))
        self.assertEqual(self.commits_during(self.view), 0)

    def test_first_view_of_a_day_expires_old_rows_in_one_commit(self):
        expired = TODAY - timedelta(days=HISTORY_DAYS)
        kept = TODAY - timedelta(days=HISTORY_DAYS - 1)
        self.add_rows(
            [(f"hostkeys:{expired}:x{index}", "1") for index in range(30)]
            + [("failedpkg:old", str(expired)), (f"pruned:{expired}", "1")]
            + [(key, "9") for key in LEGACY_KEYS]
        )
        survivors = [
            (f"day:{kept}:packages", "5"),
            ("failedpkg:kept", str(kept)),
            ("unrelated", "1"),
        ]
        self.add_rows(survivors)

        # expiry with its marker, the count, the sites
        self.assertEqual(self.commits_during(self.view), 3)
        self.assertEqual(
            self.rows(),
            sorted([*survivors, *self.day_rows(TODAY, 3, "dd", "nx", "sf")]),
        )

    def test_next_day_gets_its_own_snapshot(self):
        self.view()
        Clock.current = TODAY + timedelta(days=1)
        self.save_sites(sf="")
        history = self.view()

        self.assertEqual(history["hosts"][-2:], [3, 2])
        self.assertEqual(history["configured"][-2:], [["DD", "NX", "SF"], ["DD", "NX"]])
        self.assertEqual(self.commits_during(self.view), 0)

    def test_concurrent_first_views_store_each_row_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            histories = list(pool.map(lambda _: self.view(), range(16)))

        self.assertEqual(self.rows(), self.day_rows(TODAY, 3, "dd", "nx", "sf"))
        self.assertEqual(histories[-1]["hosts"][-1], 3)

    def test_unreadable_custom_source_does_not_recurse(self):
        DataBase("custom_sources").store("a1", "not encrypted")
        with patch.object(
            custom_sources, "_read_rows", wraps=custom_sources._read_rows
        ) as read:
            record_configured_hostnames()

        # the nested call from marking the issue records the first day itself
        self.assertLessEqual(read.call_count, 2)
        self.assertIn((f"hosts:{TODAY}:n", "3"), self.rows())
        self.assertIn((f"hostkeys:{TODAY}:sf", "1"), self.rows())


if __name__ == "__main__":
    unittest.main()
