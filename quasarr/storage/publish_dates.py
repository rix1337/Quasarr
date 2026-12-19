"""Persistent dates for releases whose sources omit publication times."""

import hashlib
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.log import debug
from quasarr.storage.sqlite_database import SQLITE_TIMEOUT_SECONDS, lock

TTL_SECONDS = 30 * 24 * 60 * 60
TABLE = "fallback_publish_dates"


class EstimatedDate(str):
    """A fallback date: behaves like the RFC 822 string it carries, but lets
    the native API report that the source did not provide the date."""


def fallback_date(source, identity, offset=timedelta(0), now=None, candidate=None):
    """Return a stable fallback date and refresh its 30-day sliding expiry."""
    raw_identity = f"{source}\0{identity}".encode("utf-8")
    key = hashlib.sha256(raw_identity).hexdigest()
    if candidate is None:
        candidate = (now or datetime.now(timezone.utc)) - offset
        candidate = _format(candidate)
    dbfile = shared_state.values.get("dbfile")
    if not dbfile:
        return EstimatedDate(candidate)
    try:
        with lock:
            current = time.time()
            conn = sqlite3.connect(dbfile, timeout=SQLITE_TIMEOUT_SECONDS)
            try:
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {TABLE} (key TEXT PRIMARY KEY, published TEXT NOT NULL, seen REAL NOT NULL)"
                )
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {TABLE}_seen ON {TABLE}(seen)"
                )
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    f"DELETE FROM {TABLE} WHERE seen <= ?", (current - TTL_SECONDS,)
                )
                row = conn.execute(
                    f"INSERT INTO {TABLE} (key, published, seen) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "seen = excluded.seen RETURNING published",
                    (key, candidate, current),
                ).fetchone()
                conn.commit()
                return EstimatedDate(row[0])
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
    except (sqlite3.Error, OSError, TimeoutError) as exc:
        debug(
            translate(
                "Could not persist fallback publication date: {type_name}",
                type_name=type(exc).__name__,
            )
        )
        return EstimatedDate(candidate)


def _format(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
