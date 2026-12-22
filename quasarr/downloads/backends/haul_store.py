"""Durable Haul ownership in Quasarr's existing SQLite database."""

import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from quasarr.storage.lock import get_lock
from quasarr.storage.sqlite_database import SQLITE_TIMEOUT_SECONDS

_database_lock = get_lock("database")
selection_lock = get_lock("haul_jobs")
cleanup_lock = get_lock("haul-cleanup")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS haul_jobs (
    package_id TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    done_dir TEXT NOT NULL,
    import_root TEXT NOT NULL,
    target_dir TEXT UNIQUE NOT NULL,
    nonce TEXT NOT NULL,
    native_id INTEGER,
    delete_files INTEGER NOT NULL DEFAULT 0,
    submitted_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN
        ('claimed', 'attached', 'removing_package', 'removing_files', 'removed'))
)
"""


def dbfile(shared_state):
    return shared_state.values.get("dbfile")


@contextmanager
def _connect(path, write=False):
    with _database_lock:
        with closing(sqlite3.connect(path, timeout=SQLITE_TIMEOUT_SECONDS)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                if write:
                    conn.execute(_SCHEMA)
                yield conn


def jobs(shared_state, package_id=None, include_removed=False):
    path = dbfile(shared_state)
    if not path or not Path(path).exists():
        return []
    with _connect(path) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'haul_jobs'"
        ).fetchone():
            return []
        if package_id is not None:
            # Use the primary key even after many completed deletions.
            row = conn.execute(
                "SELECT * FROM haul_jobs WHERE package_id = ?", (package_id,)
            ).fetchone()
            return (
                [row] if row and (include_removed or row["state"] != "removed") else []
            )
        return conn.execute(
            "SELECT * FROM haul_jobs WHERE ? OR state != 'removed' ORDER BY rowid",
            (include_removed,),
        ).fetchall()


def claim(shared_state, package_id, title, instance, target_dir):
    with _connect(dbfile(shared_state), write=True) as conn:
        return conn.execute(
            """INSERT INTO haul_jobs
               (package_id, title, url, done_dir, import_root, target_dir, nonce,
                submitted_at, state)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'claimed')
               ON CONFLICT(package_id) DO UPDATE SET
                   title = excluded.title, url = excluded.url, done_dir = excluded.done_dir,
                   import_root = excluded.import_root, target_dir = excluded.target_dir,
                   nonce = excluded.nonce, submitted_at = excluded.submitted_at,
                   native_id = NULL, delete_files = 0, state = 'claimed'
               WHERE haul_jobs.state = 'removed'
               RETURNING *""",
            (package_id, title, *instance, target_dir, uuid4().hex, int(time.time())),
        ).fetchone()


def transition(shared_state, job, state, native_id=None, delete_files=False):
    """Compare and swap so stale polling cannot undo a removal."""
    with _connect(dbfile(shared_state), write=True) as conn:
        return bool(
            conn.execute(
                """UPDATE haul_jobs SET state = ?, native_id = COALESCE(?, native_id),
                       delete_files = MAX(delete_files, ?)
                   WHERE package_id = ? AND nonce = ? AND state = ? AND native_id IS ?""",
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


def release(shared_state, job):
    with _connect(dbfile(shared_state), write=True) as conn:
        return bool(
            conn.execute(
                """DELETE FROM haul_jobs
                   WHERE package_id = ? AND nonce = ? AND state = 'claimed' AND native_id IS NULL""",
                (job["package_id"], job["nonce"]),
            ).rowcount
        )


def forget_receipt(shared_state, package_id):
    if not jobs(shared_state, package_id, include_removed=True):
        return
    with _connect(dbfile(shared_state), write=True) as conn:
        conn.execute(
            "DELETE FROM haul_jobs WHERE package_id = ? AND state = 'removed'",
            (package_id,),
        )
