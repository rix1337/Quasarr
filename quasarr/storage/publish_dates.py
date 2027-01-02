"""Persistent dates for releases whose sources omit publication times."""

import hashlib
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.log import debug
from quasarr.storage.sqlite_database import SQLITE_TIMEOUT_SECONDS, lock

REFRESH_SECONDS = 24 * 60 * 60
# A stored sighting may be a day old, so 30 days without one end a day later.
TTL_SECONDS = 30 * 24 * 60 * 60 + REFRESH_SECONDS
TABLE = "fallback_publish_dates"


class EstimatedDate(str):
    """A fallback date: behaves like the RFC 822 string it carries, but lets
    the native API report that the source did not provide the date."""

    # Identifies the release until `store_dates` settled its date.
    key = None


def fallback_date(source, identity, offset=timedelta(0), now=None, candidate=None):
    """Estimate a date. `store_dates` makes it stable before it is shown."""
    if candidate is None:
        candidate = (now or datetime.now(timezone.utc)) - offset
        candidate = _format(candidate)
    estimate = EstimatedDate(candidate)
    raw_identity = f"{source}\0{identity}".encode("utf-8")
    estimate.key = hashlib.sha256(raw_identity).hexdigest()
    return estimate


def read_date(value):
    """The moment a release date names, or None when it cannot be read.

    Sources write RFC 822 or ISO 8601 dates. An ISO date without a zone is only
    readable as an estimate, which some sources write in local time.
    """
    text = str(value or "").strip()
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.astimezone() if isinstance(value, EstimatedDate) else None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def store_dates(dates):
    """Replace every estimate with the first date stored for its release.

    All dates share one transaction, because each commit waits for the disk
    while it blocks every other user of the database. Dates that did not come
    from `fallback_date` are returned as they are.
    """
    first = {}
    for date in dates:
        if getattr(date, "key", None):
            first.setdefault(date.key, str(date))
    dbfile = shared_state.values.get("dbfile") if first else None
    if dbfile:
        try:
            first = _store(dbfile, first)
        except (sqlite3.Error, OSError, TimeoutError) as exc:
            debug(
                translate(
                    "Could not persist fallback publication date: {type_name}",
                    type_name=type(exc).__name__,
                )
            )
    return [
        EstimatedDate(first[date.key]) if getattr(date, "key", None) else date
        for date in dates
    ]


def _store(dbfile, candidates):
    with lock:
        current = time.time()
        conn = sqlite3.connect(dbfile, timeout=SQLITE_TIMEOUT_SECONDS)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {TABLE} (key TEXT PRIMARY KEY, published TEXT NOT NULL, seen REAL NOT NULL)"
            )
            conn.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_seen ON {TABLE}(seen)")
            rows = {
                key: conn.execute(
                    f"SELECT published FROM {TABLE} WHERE key = ? AND seen > ?",
                    (key, current - REFRESH_SECONDS),
                ).fetchone()
                for key in candidates
            }
            if not all(rows.values()):
                conn.execute(
                    f"DELETE FROM {TABLE} WHERE seen <= ?", (current - TTL_SECONDS,)
                )
                rows = {
                    key: conn.execute(
                        f"INSERT INTO {TABLE} (key, published, seen) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET "
                        "seen = excluded.seen RETURNING published",
                        (key, candidate, current),
                    ).fetchone()
                    for key, candidate in candidates.items()
                }
            conn.commit()
            return {key: row[0] for key, row in rows.items()}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _format(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
