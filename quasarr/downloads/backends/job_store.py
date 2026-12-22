"""Durable ownership of downloader jobs in Quasarr's existing SQLite database."""

import math
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from quasarr.storage.lock import get_lock
from quasarr.storage.sqlite_database import SQLITE_TIMEOUT_SECONDS

_database_lock = get_lock("database")
# Settings and claims of all downloaders share this lock.
selection_lock = get_lock("downloader_selection")
# How long a job has to stay missing on its server before it counts as gone.
MISSING_TIMEOUT = 60
# Time left is estimated over reads this far apart, and over the last few of them.
PACE_INTERVAL = 5
PACE_READS = 6


@contextmanager
def _connect(path):
    with _database_lock:
        with closing(sqlite3.connect(path, timeout=SQLITE_TIMEOUT_SECONDS)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn


class Observations:
    """How long this process has seen the same values. Needs no shared clock."""

    def __init__(self):
        self._lock = threading.Lock()
        self._seen = {}
        self._loaded = {}

    def unchanged_for(self, job, kind, value, now=None):
        """Seconds since `value` was first seen.

        `now` is when it was read, so a repeated old read adds no time.
        """
        key, now = (job["nonce"], kind), time.monotonic() if now is None else now
        with self._lock:
            seen = self._seen.get(key)
            if seen is None or seen[0] != value:
                seen = self._seen[key] = (value, now)
        return now - seen[1]

    def seconds_left(self, job, loaded, total):
        """The rest divided by the speed of the last reads, or None if unknown."""
        now = time.monotonic()
        with self._lock:
            reads = self._loaded.get(job["nonce"], [])
            if not reads or loaded < reads[-1][1]:
                reads = [(now, loaded)]
            elif now - reads[-1][0] >= PACE_INTERVAL:
                reads = [*reads, (now, loaded)][-PACE_READS:]
            self._loaded[job["nonce"]] = reads
        elapsed = reads[-1][0] - reads[0][0]
        return time_left(
            loaded, total, (reads[-1][1] - reads[0][1]) / elapsed if elapsed else 0
        )

    def stopped(self, job):
        """Forget the speed, so that a pause does not count as slow."""
        with self._lock:
            self._loaded.pop(job["nonce"], None)

    def keep(self, jobs):
        """Forget every other job."""
        nonces = {job["nonce"] for job in jobs}
        with self._lock:
            for key in [key for key in self._seen if key[0] not in nonces]:
                del self._seen[key]
            for nonce in self._loaded.keys() - nonces:
                del self._loaded[nonce]


def time_left(loaded, total, speed):
    """Whole seconds, or None while the size or the speed is unknown."""
    if not total or speed <= 0:
        return None
    return math.ceil(max(0, total - loaded) / speed)


class JobStore:
    """One table of jobs. `instance` names the columns that pin a server."""

    def __init__(self, table, cleanup_lock, instance):
        self.table = table
        self.cleanup_lock = get_lock(cleanup_lock)
        self.selection_lock = selection_lock
        self.instance = instance
        columns = "\n".join(f"    {name} TEXT NOT NULL," for name in instance)
        self._schema = f"""
CREATE TABLE IF NOT EXISTS {table} (
    package_id TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL,
{columns}
    target_dir TEXT UNIQUE NOT NULL,
    nonce TEXT NOT NULL,
    native_id INTEGER,
    delete_files INTEGER NOT NULL DEFAULT 0,
    submitted_at INTEGER NOT NULL,
    finished_size INTEGER,
    finished_archive INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK(state IN
        ('claimed', 'attached', 'removing_package', 'removing_files', 'removed'))
)
"""

    @staticmethod
    def dbfile(shared_state):
        return shared_state.values.get("dbfile")

    @contextmanager
    def _write(self, shared_state):
        with _connect(self.dbfile(shared_state)) as conn:
            conn.execute(self._schema)
            yield conn

    def jobs(self, shared_state, package_id=None, include_removed=False):
        path = self.dbfile(shared_state)
        if not path or not Path(path).exists():
            return []
        with _connect(path) as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (self.table,),
            ).fetchone():
                return []
            if package_id is not None:
                # Use the primary key even after many completed deletions.
                row = conn.execute(
                    f"SELECT * FROM {self.table} WHERE package_id = ?", (package_id,)
                ).fetchone()
                return (
                    [row]
                    if row and (include_removed or row["state"] != "removed")
                    else []
                )
            return conn.execute(
                f"SELECT * FROM {self.table} WHERE ? OR state != 'removed' ORDER BY rowid",
                (include_removed,),
            ).fetchall()

    def owns(self, shared_state, package_id, include_removed=False):
        return bool(package_id and self.jobs(shared_state, package_id, include_removed))

    def removing(self, shared_state, package_id):
        """Whether a removal was asked for that the server has not finished."""
        jobs = self.jobs(shared_state, package_id) if package_id else []
        return bool(jobs) and jobs[0]["state"].startswith("removing_")

    def holds_server(self, shared_state):
        """Whether a job still needs this server. One being removed does not."""
        return any(
            not job["state"].startswith("removing_") for job in self.jobs(shared_state)
        )

    def drop_removals(self, shared_state):
        """Give up on removals from a server that is no longer configured."""
        with self._write(shared_state) as conn:
            conn.execute(
                f"""UPDATE {self.table} SET state = 'removed'
                    WHERE state IN ('removing_package', 'removing_files')"""
            )

    def claim(self, shared_state, package_id, title, instance, target_dir):
        values = {
            "package_id": package_id,
            "title": title,
            **dict(zip(self.instance, instance, strict=True)),
            "target_dir": target_dir,
            "nonce": uuid4().hex,
            "submitted_at": int(time.time()),
            "state": "claimed",
        }
        with self._write(shared_state) as conn:
            # A new claim starts clean, so drop the receipt of a removed job.
            conn.execute(
                f"DELETE FROM {self.table} WHERE package_id = ? AND state = 'removed'",
                (package_id,),
            )
            return conn.execute(
                f"""INSERT INTO {self.table} ({", ".join(values)})
                    VALUES ({", ".join("?" * len(values))})
                    ON CONFLICT(package_id) DO NOTHING
                    RETURNING *""",
                tuple(values.values()),
            ).fetchone()

    def transition(self, shared_state, job, state, native_id=None, delete_files=False):
        """Compare and swap so stale polling cannot undo a removal."""
        with self._write(shared_state) as conn:
            return bool(
                conn.execute(
                    f"""UPDATE {self.table} SET state = ?,
                           native_id = COALESCE(?, native_id),
                           delete_files = MAX(delete_files, ?)
                       WHERE package_id = ? AND nonce = ? AND state = ?
                           AND native_id IS ?""",
                    (
                        state,
                        native_id,
                        delete_files,
                        job["package_id"],
                        job["nonce"],
                        job["state"],
                        job["native_id"],
                    ),
                ).rowcount
            )

    def record(self, shared_state, job, **values):
        """Store facts about an attached job without changing its state."""
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._write(shared_state) as conn:
            return bool(
                conn.execute(
                    f"""UPDATE {self.table} SET {assignments}
                        WHERE package_id = ? AND nonce = ? AND state = 'attached'""",
                    (*values.values(), job["package_id"], job["nonce"]),
                ).rowcount
            )

    def release(self, shared_state, job, staged=False):
        """Drop a claim. `staged` also covers one whose empty package is known."""
        with self._write(shared_state) as conn:
            return bool(
                conn.execute(
                    f"""DELETE FROM {self.table}
                       WHERE package_id = ? AND nonce = ? AND state = 'claimed'
                           AND (? OR native_id IS NULL)""",
                    (job["package_id"], job["nonce"], staged),
                ).rowcount
            )

    def forget_receipt(self, shared_state, package_id):
        if not self.jobs(shared_state, package_id, include_removed=True):
            return
        with self._write(shared_state) as conn:
            conn.execute(
                f"DELETE FROM {self.table} WHERE package_id = ? AND state = 'removed'",
                (package_id,),
            )
