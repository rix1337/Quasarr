# -*- coding: utf-8 -*-

import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

from quasarr.providers import shared_state
from quasarr.storage.sqlite_database import SQLITE_BUSY_TIMEOUT_MS, DataBase


class SQLiteDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.dbfile = os.path.join(self.tmpdir.name, "Quasarr.db")
        shared_state.values = {"dbfile": self.dbfile}
        shared_state.lock = None
        # Retries after a lock error wait for seconds. No test needs that wait.
        sleep = patch("quasarr.storage.sqlite_database.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_short_lived_wrapper_releases_its_connection(self):
        db = DataBase("statistics")
        conn = db._conn
        db.increment("total")
        del db
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        self.assertEqual(int(DataBase("statistics").retrieve("total")), 1)

    def test_count_keys_counts_distinct_packages_not_rows(self):
        db = DataBase("protected")
        self.addCleanup(db._conn.close)
        self.assertEqual(db.count_keys(), 0)
        db.store("one", "first")
        db.store("one", "second")
        db.store("two", "another")
        self.assertEqual(db.count_keys(), 2)

    def test_index_preserves_existing_multi_value_table(self):
        with closing(sqlite3.connect(self.dbfile)) as conn:
            conn.execute("CREATE TABLE imdb_metadata (key, value)")
            conn.executemany(
                "INSERT INTO imdb_metadata VALUES (?, ?)",
                [("a", "first"), ("a", "second")],
            )
            conn.commit()
        db = DataBase("imdb_metadata")
        self.addCleanup(db._conn.close)
        self.assertEqual(db.retrieve("a"), "first")
        self.assertEqual(db.retrieve_all("a"), ["first", "second"])
        self.assertIn(
            "idx_imdb_metadata_key",
            str(
                db._conn.execute(
                    "EXPLAIN QUERY PLAN SELECT value FROM imdb_metadata WHERE key=?",
                    ("a",),
                ).fetchall()
            ),
        )
        with closing(sqlite3.connect(self.dbfile)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM imdb_metadata").fetchone(), (2,)
            )

    def test_read_only_legacy_store_can_skip_optional_index(self):
        with closing(sqlite3.connect(self.dbfile)) as conn:
            conn.execute("CREATE TABLE failed (key, value)")
            conn.execute("INSERT INTO failed VALUES ('a','kept')")
            conn.commit()
            conn.execute("PRAGMA query_only=ON")
            with patch.object(DataBase, "_connect_with_retry", return_value=conn):
                self.assertEqual(DataBase("failed").retrieve("a"), "kept")

    def test_concurrent_increments_and_first_seen_marker(self):
        def increment(_):
            db = DataBase("statistics")
            with closing(db._conn):
                db.increment("total")
                db.increment("failed", marker=("failedpkg:example", "today"))

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(increment, range(40)))
        db = DataBase("statistics")
        with closing(db._conn):
            self.assertEqual(db.retrieve("total"), "40")
            self.assertEqual(db.retrieve("failed"), "1")
            db._conn.execute(
                "CREATE TRIGGER stop BEFORE INSERT ON statistics WHEN NEW.key='stop' BEGIN SELECT RAISE(ABORT,'stop'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.increment("stop", marker=("failedpkg:other", "today"))
            self.assertIsNone(db.retrieve("failedpkg:other"))

    def test_update_many_sets_and_deletes_in_one_transaction(self):
        db = DataBase("statistics")
        self.addCleanup(db._conn.close)
        for key, value in (("a", "1"), ("b", "1"), ("b", "2"), ("c", "1")):
            db.store(key, value)
        before = db._conn.total_changes
        db.update_many({"a": "1"})
        self.assertEqual(db._conn.total_changes, before)

        db.update_many({"a": "2", "b": "1", "d": "1"}, delete=["c", "missing"])
        self.assertEqual(
            db._conn.execute(
                "SELECT key, value FROM statistics ORDER BY key"
            ).fetchall(),
            [("a", "2"), ("b", "1"), ("d", "1")],
        )

        # a value sqlite cannot bind fails the whole batch
        with self.assertRaises(sqlite3.Error):
            db.update_many({"a": "3", "e": object()}, delete=["d"])
        self.assertFalse(db._conn.in_transaction)
        self.assertEqual(db.retrieve_all_titles(), [["a", "2"], ["b", "1"], ["d", "1"]])

    def test_update_many_retries_a_locked_database(self):
        db = DataBase("statistics")
        self.addCleanup(db._conn.close)
        db._conn.execute("PRAGMA busy_timeout = 0")
        with closing(sqlite3.connect(self.dbfile)) as other:
            other.execute("BEGIN IMMEDIATE")
            with patch(
                "quasarr.storage.sqlite_database.time.sleep",
                side_effect=lambda _delay: other.rollback(),
            ) as sleep:
                db.update_many({"a": "1"})
        sleep.assert_called_once()
        self.assertEqual(db.retrieve("a"), "1")

    def test_crud_operations_survive_maintenance(self):
        db = DataBase("example_table")

        self.assertTrue(db.store("first", "one"))
        self.assertTrue(db.update_store("first", "two"))
        self.assertEqual("two", db.retrieve("first"))
        self.assertEqual([["first", "two"]], db.retrieve_all_titles())

        self.assertTrue(DataBase.maintain(self.dbfile))
        reopened = DataBase("example_table")

        self.assertEqual("two", reopened.retrieve("first"))
        self.assertTrue(reopened.delete("first"))
        self.assertIsNone(reopened.retrieve("first"))
        db._conn.close()
        reopened._conn.close()

    def test_rejects_invalid_table_name(self):
        with self.assertRaises(ValueError):
            DataBase("bad-table")

    def test_maintenance_skips_when_connection_fails(self):
        with patch.object(
            DataBase,
            "_connect_with_retry",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            self.assertIsNone(DataBase.maintain(self.dbfile))

    def test_non_lock_connection_error_uses_generic_database_log(self):
        with (
            patch.object(
                DataBase,
                "_connect",
                side_effect=sqlite3.OperationalError("unable to open database file"),
            ),
            patch.object(DataBase, "_log_locked_database") as lock_log,
            patch("quasarr.storage.sqlite_database.error") as generic_log,
        ):
            with self.assertRaises(sqlite3.OperationalError):
                DataBase._connect_with_retry(self.dbfile)

        lock_log.assert_not_called()
        generic_log.assert_called_once()

    @patch("quasarr.i18n._catalog", lambda: {})
    def test_integrity_error_uses_recovery_log(self):
        for message in (
            "database disk image is malformed",
            "file is not a database",
            "database is corrupt",
            "file is encrypted or is not a database",
        ):
            with self.subTest(message=message):
                with (
                    patch.object(
                        DataBase,
                        "_connect",
                        side_effect=sqlite3.OperationalError(message),
                    ),
                    patch("quasarr.storage.sqlite_database.error") as error_log,
                ):
                    with self.assertRaises(sqlite3.OperationalError):
                        DataBase._connect_with_retry(self.dbfile)

                error_log.assert_called_once()
                self.assertIn("Restore a healthy backup", error_log.call_args.args[0])

    @patch("quasarr.i18n._catalog", lambda: {})
    def test_database_error_uses_recovery_log(self):
        with (
            patch.object(
                DataBase,
                "_connect",
                side_effect=sqlite3.DatabaseError("file is not a database"),
            ),
            patch("quasarr.storage.sqlite_database.error") as error_log,
        ):
            with self.assertRaises(sqlite3.DatabaseError):
                DataBase._connect_with_retry(self.dbfile)

        error_log.assert_called_once()
        self.assertIn("Restore a healthy backup", error_log.call_args.args[0])

    def test_busy_timeout_setup_error_closes_connection(self):
        class FakeConnection:
            def __init__(self):
                self.closed = False

            def execute(self, query):
                if query == f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}":
                    raise sqlite3.OperationalError("database is locked")
                return self

            def fetchone(self):
                return ("wal",)

            def close(self):
                self.closed = True

        fake_connection = FakeConnection()

        with patch("sqlite3.connect", return_value=fake_connection):
            with self.assertRaises(sqlite3.OperationalError):
                DataBase._connect(self.dbfile)

        self.assertTrue(fake_connection.closed)

    def test_connect_does_not_force_wal_mode(self):
        db = DataBase("example_table")
        try:
            journal_mode = db._conn.execute("PRAGMA journal_mode").fetchone()
            self.assertEqual("delete", str(journal_mode[0]).lower())
        finally:
            db._conn.close()

    def test_maintenance_converts_existing_wal_database_back_to_delete(self):
        conn = sqlite3.connect(self.dbfile)
        try:
            journal_mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            self.assertEqual("wal", str(journal_mode[0]).lower())
            conn.execute("CREATE TABLE example_table (key, value)")
            conn.commit()
        finally:
            conn.close()

        self.assertTrue(DataBase.maintain(self.dbfile))

        conn = sqlite3.connect(self.dbfile)
        try:
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()
            self.assertEqual("delete", str(journal_mode[0]).lower())
        finally:
            conn.close()

    def test_maintenance_skips_vacuum_when_existing_wal_checkpoint_is_busy(self):
        class FakeConnection:
            def __init__(self):
                self.query = None
                self.vacuum_ran = False

            def execute(self, query):
                self.query = query
                if query == "VACUUM":
                    self.vacuum_ran = True
                return self

            def fetchone(self):
                if self.query == "PRAGMA integrity_check":
                    return ("ok",)
                if self.query == "PRAGMA journal_mode":
                    return ("wal",)
                if self.query == "PRAGMA wal_checkpoint(TRUNCATE)":
                    return (1, 0, 0)
                return None

            def close(self):
                pass

        connection = FakeConnection()

        with (
            patch.object(DataBase, "_connect_with_retry", return_value=connection),
            patch("quasarr.storage.sqlite_database.warn") as warn_log,
        ):
            self.assertIsNone(DataBase.maintain(self.dbfile))

        self.assertFalse(connection.vacuum_ran)
        warn_log.assert_called_once()

    def test_rollback_failure_does_not_mask_original_write_error(self):
        class FakeConnection:
            def execute(self, *_args):
                raise sqlite3.OperationalError("database is locked")

            def rollback(self):
                raise sqlite3.OperationalError("rollback failed")

        db = object.__new__(DataBase)
        db._table = "example_table"
        db._conn = FakeConnection()

        with (
            patch("quasarr.storage.sqlite_database.warn") as warn_log,
            self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"),
        ):
            db.delete("first")

        warn_log.assert_called()

    def test_sqlite_lock_variants_are_retried_as_lock_errors(self):
        for message in (
            "database is locked",
            "database table is locked",
            "database schema is locked",
            "database is busy",
        ):
            with self.subTest(message=message):
                attempts = {"count": 0}
                connection = object()

                def flaky_connect(
                    _dbfile,
                    error_message=message,
                    state=attempts,
                    conn=connection,
                ):
                    state["count"] += 1
                    if state["count"] == 1:
                        raise sqlite3.OperationalError(error_message)
                    return conn

                with patch.object(DataBase, "_connect", side_effect=flaky_connect):
                    self.assertIs(DataBase._connect_with_retry(self.dbfile), connection)
                self.assertEqual(2, attempts["count"])

    def test_maintenance_reports_integrity_failure(self):
        class FakeConnection:
            def execute(self, query):
                if query == "PRAGMA integrity_check":
                    return self
                return self

            def fetchone(self):
                return ("database disk image is malformed",)

            def close(self):
                pass

        with patch.object(
            DataBase, "_connect_with_retry", return_value=FakeConnection()
        ):
            self.assertFalse(DataBase.maintain(self.dbfile))

    def test_maintenance_reports_integrity_check_operational_error(self):
        class FakeConnection:
            def execute(self, _query):
                raise sqlite3.OperationalError("database disk image is malformed")

            def close(self):
                pass

        with patch.object(
            DataBase, "_connect_with_retry", return_value=FakeConnection()
        ):
            self.assertFalse(DataBase.maintain(self.dbfile))

    def test_maintenance_reports_integrity_check_database_error(self):
        class FakeConnection:
            def execute(self, _query):
                raise sqlite3.DatabaseError("database disk image is malformed")

            def close(self):
                pass

        with patch.object(
            DataBase, "_connect_with_retry", return_value=FakeConnection()
        ):
            self.assertFalse(DataBase.maintain(self.dbfile))

    def test_ensure_table_does_not_touch_schema_when_table_exists(self):
        class FakeResult:
            def fetchall(self):
                return [("CREATE TABLE example_table (key, value)",)]

        class FakeConnection:
            def __init__(self):
                self.commits = 0
                self.create_count = 0

            def execute(self, query, _params=None):
                if query.startswith("CREATE TABLE"):
                    self.create_count += 1
                return FakeResult()

            def commit(self):
                self.commits += 1

        db = object.__new__(DataBase)
        db._table = "example_table"
        db._conn = FakeConnection()

        db._ensure_table()

        self.assertEqual(0, db._conn.create_count)
        self.assertEqual(0, db._conn.commits)

    def test_ensure_table_rolls_back_failed_create_transaction_before_retry(self):
        class FakeResult:
            def fetchall(self):
                return []

        class FakeConnection:
            def __init__(self):
                self.commits = 0
                self.rollbacks = 0

            def execute(self, query, _params=None):
                return FakeResult()

            def commit(self):
                self.commits += 1
                if self.commits == 1:
                    raise sqlite3.OperationalError("database is locked")

            def rollback(self):
                self.rollbacks += 1

        db = object.__new__(DataBase)
        db._table = "example_table"
        db._conn = FakeConnection()

        db._ensure_table()

        self.assertEqual(2, db._conn.commits)
        self.assertEqual(1, db._conn.rollbacks)

    def test_init_closes_connection_when_table_setup_fails(self):
        class FakeConnection:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        fake_connection = FakeConnection()

        with (
            patch.object(DataBase, "_connect_with_retry", return_value=fake_connection),
            patch.object(
                DataBase,
                "_ensure_table",
                side_effect=sqlite3.OperationalError("database is locked"),
            ),
            self.assertRaises(sqlite3.OperationalError),
        ):
            DataBase("example_table")

        self.assertTrue(fake_connection.closed)


if __name__ == "__main__":
    unittest.main()
