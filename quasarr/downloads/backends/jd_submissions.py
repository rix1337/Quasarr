"""Which releases are on their way to JDownloader, visible to every worker.

JDownloader keeps its own jobs, so Quasarr has no claim that another downloader
could see. This is kept in the shared state only, as it means nothing after a
restart. Write it only while holding `selection_lock`, but never send while holding it.
"""

import threading
import time
from contextlib import contextmanager
from uuid import uuid4

from quasarr.downloads.backends.contract import Submission
from quasarr.i18n import LogMessage

_KEY = "jd_submissions"
# A worker that died cannot settle its reservation. No request takes this long.
TIMEOUT = 600
_grab = threading.local()


@contextmanager
def grab():
    """Remember when the grab in this thread started."""
    previous = getattr(_grab, "started", None)
    _grab.started = time.monotonic()
    try:
        yield
    finally:
        _grab.started = previous


def _current(shared_state):
    now = time.monotonic()
    return {
        package_id: entry
        for package_id, entry in (shared_state.values.get(_KEY) or {}).items()
        if entry["since"] + TIMEOUT > now
    }


def existing(shared_state, package_id):
    """The answer to a grab that JDownloader is getting or just got, or None."""
    entry = _current(shared_state).get(package_id)
    if entry is None:
        return None
    if not entry["accepted"]:
        # The other grab can still fail, so this one must not count as accepted.
        return Submission("unavailable", LogMessage("JDownloader is unavailable."))
    # Only a grab that was already running can have missed the new package. A later
    # one may follow a removal in JDownloader itself, which Quasarr never sees.
    started = getattr(_grab, "started", None)
    if started is not None and started <= entry["since"]:
        return Submission("accepted")
    return None


def reserve(shared_state, package_id):
    entry = {"nonce": uuid4().hex, "accepted": False, "since": time.monotonic()}
    shared_state.values[_KEY] = {**_current(shared_state), package_id: entry}
    return entry["nonce"]


def settle(shared_state, package_id, nonce, accepted):
    """End a reservation. Grabs that are still running can see accepted links."""
    entries = _current(shared_state)
    if package_id in entries and entries[package_id]["nonce"] != nonce:
        return
    entries.pop(package_id, None)
    if accepted:
        entries[package_id] = {
            "nonce": nonce,
            "accepted": True,
            "since": time.monotonic(),
        }
    shared_state.values[_KEY] = entries
