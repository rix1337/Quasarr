import multiprocessing
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from datetime import datetime, timezone
from unittest.mock import patch

from quasarr import search
from quasarr.api.native.releases import with_readable_dates
from quasarr.providers import shared_state
from quasarr.storage import publish_dates
from quasarr.storage.publish_dates import (
    REFRESH_SECONDS,
    TTL_SECONDS,
    EstimatedDate,
    read_date,
    store_dates,
)

DAY = 24 * 60 * 60


def fallback_date(*args, **kwargs):
    [date] = store_dates([publish_dates.fallback_date(*args, **kwargs)])
    return date


def _store_in_process(dbfile, candidate, results):
    shared_state.values = {"dbfile": dbfile}
    results.put(str(fallback_date("aa", "release", candidate=candidate)))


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

    def batch(self, prefix, count=100, candidate="first"):
        return [
            publish_dates.fallback_date("aa", f"{prefix}{i}", candidate=candidate)
            for i in range(count)
        ]

    def writes(self, call):
        """Commits that changed the database file, by SQLite's change counter."""

        def counter():
            try:
                with open(shared_state.values["dbfile"], "rb") as file:
                    return int.from_bytes(file.read(28)[24:28], "big")
            except FileNotFoundError:
                return 0

        before = counter()
        call()
        return counter() - before

    def test_a_batch_is_one_commit_and_a_repeat_writes_nothing(self):
        self.assertEqual(1, self.writes(lambda: store_dates(self.batch("a"))))
        self.assertEqual(1, self.writes(lambda: store_dates(self.batch("b"))))
        repeat = []
        self.assertEqual(
            0,
            self.writes(
                lambda: repeat.extend(store_dates(self.batch("a", candidate="later")))
            ),
        )
        self.assertEqual(["first"] * 100, repeat)

    def test_a_search_stores_its_dates_once_before_caching_them(self):
        def run(candidate):
            future = Future()
            with patch.object(search.search_cache, "set") as cache:
                search._run_source_search(
                    lambda: (
                        [
                            {"details": {"title": date.key, "date": date}}
                            for date in self.batch("a", candidate=candidate)
                        ]
                        + [{"details": {"title": "dated", "date": "source-date"}}]
                    ),
                    future,
                    ("key", 300),
                    time.time() - 1,
                )
            self.assertIs(future.result(), cache.call_args.args[1])
            return [release["details"]["date"] for release in future.result()]

        self.assertEqual(1, self.writes(lambda: run("first")))
        repeated = []
        self.assertEqual(0, self.writes(lambda: repeated.extend(run("later"))))
        self.assertEqual(["first"] * 100 + ["source-date"], repeated)
        self.assertIsInstance(repeated[0], EstimatedDate)
        self.assertNotIsInstance(repeated[-1], EstimatedDate)

    def test_dates_of_every_format_sort_together(self):
        newest_first = [
            "Sat, 02 Jan 2027 15:00:00 +0100",
            "2027-01-02T13:30:00.000Z",
            EstimatedDate("Sat, 02 Jan 2027 13:00:00 +0000"),
            "2027-01-02T12:30:00.000000Z",
        ]
        moments = [read_date(date) for date in newest_first]
        self.assertEqual(sorted(moments, reverse=True), moments)
        for unreadable in (None, "", "last week", "2027-01-02 12:00:00"):
            self.assertIsNone(read_date(unreadable))

    def test_a_source_dropped_from_the_response_still_stores_its_dates(self):
        answered = threading.Event()

        class Source:
            initials = "aa"

            @staticmethod
            def search(*_):
                answered.wait(10)
                [date] = self.batch("late", 1)
                return [{"details": {"title": "late", "date": date}}]

        executor = search.SearchExecutor(deadline=time.time() + 0.1)
        executor.add(Source, ("late", 0, 2000), {}, use_cache=True)
        cached = threading.Event()
        with patch.object(
            search.search_cache, "set", side_effect=lambda *_, **__: cached.set()
        ):
            results = executor.run_all()[0]
            answered.set()
            self.assertTrue(cached.wait(10))
        self.assertEqual([], results)
        self.assertEqual(["first"], store_dates(self.batch("late", 1, "later")))

    def test_the_native_api_estimates_unreadable_dates_in_one_commit(self):
        releases = [
            {"details": {"title": f"a{i}", "date": "2026-11-02 03:04:05"}}
            for i in range(50)
        ]
        filled = []
        for writes in (1, 0):
            self.assertEqual(
                writes,
                self.writes(lambda: filled.append(with_readable_dates(releases))),
            )
        self.assertEqual(filled[0], filled[1])
        self.assertEqual("2026-11-02 03:04:05", releases[0]["details"]["date"])

    def test_a_known_date_survives_new_neighbours_and_duplicates(self):
        store_dates(self.batch("a", 1, "first"))
        dates = self.batch("a", 2, "second") + self.batch("a", 2, "third")
        self.assertEqual(["first", "second"] * 2, store_dates(dates))

    def test_dates_that_need_no_storage_do_not_open_the_database(self):
        with patch.object(publish_dates.sqlite3, "connect") as connect:
            dates = [None, "", "source-date", EstimatedDate("stored")]
            self.assertEqual(dates, store_dates(dates))
            self.assertEqual([], store_dates([]))
        connect.assert_not_called()

    def test_a_release_still_seen_within_30_days_keeps_its_date(self):
        clock = patch("quasarr.storage.publish_dates.time.time")
        with clock as now:
            now.return_value = 0
            fallback_date("aa", "release", candidate="first")
            # too soon to be written, yet the 30 days start again here
            now.return_value = REFRESH_SECONDS - 1
            self.assertEqual(
                0, self.writes(lambda: fallback_date("aa", "release", candidate="x"))
            )
            now.return_value += 30 * DAY
            self.assertEqual("first", fallback_date("aa", "release", candidate="x"))
            # that sighting was written, so the date slides on
            now.return_value += 30 * DAY
            self.assertEqual("first", fallback_date("aa", "release", candidate="x"))

    def test_parallel_first_searches_agree_on_one_date(self):
        barrier = threading.Barrier(8)
        results = []

        def run(candidate):
            dates = self.batch("a", 20, candidate)
            barrier.wait()
            results.append(store_dates(dates))

        threads = [threading.Thread(target=run, args=(f"c{i}",)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(8, len(results))
        self.assertEqual(1, len({date for dates in results for date in dates}))

    def test_other_processes_and_restarts_get_the_same_date(self):
        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        workers = [
            context.Process(
                target=_store_in_process,
                args=(shared_state.values["dbfile"], f"c{i}", results),
            )
            for i in range(2)
        ]
        for worker in workers:
            worker.start()
        dates = {results.get(timeout=30) for _ in workers}
        for worker in workers:
            worker.join()
        dates.add(str(fallback_date("aa", "release", candidate="restarted")))
        self.assertEqual(1, len(dates))

    def test_a_failing_database_leaves_the_candidates(self):
        for error in (sqlite3.OperationalError("locked"), OSError(), TimeoutError()):
            with patch.object(publish_dates.sqlite3, "connect", side_effect=error):
                self.assertEqual(["first"] * 3, store_dates(self.batch("a", 3)))
        shared_state.values["dbfile"] = os.path.join(self.tmp.name, "missing", "db")
        self.assertEqual(["first"] * 3, store_dates(self.batch("a", 3)))
        shared_state.values = {}
        self.assertEqual(["first"] * 3, store_dates(self.batch("a", 3)))

    def test_a_failed_write_keeps_the_stored_dates(self):
        store_dates(self.batch("a", 1))
        db = sqlite3.connect(shared_state.values["dbfile"])
        db.execute(
            "CREATE TRIGGER full BEFORE INSERT ON fallback_publish_dates "
            "BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )
        db.commit()
        dates = self.batch("a", 1, "later") + self.batch("b", 1, "new")
        self.assertEqual(["later", "new"], store_dates(dates))
        db.execute("DROP TRIGGER full")
        db.commit()
        db.close()
        self.assertEqual(["first"], store_dates(self.batch("a", 1, "later")))


if __name__ == "__main__":
    unittest.main()
