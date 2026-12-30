# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
"""Send release notifications in the background, in the order they were queued."""

import json
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable

from quasarr.i18n import translate
from quasarr.providers.log import info, warn
from quasarr.providers.notifications import (
    send_notification,
    send_tracked_notification,
    update_release_notification,
)
from quasarr.providers.notifications.helpers.notification_types import (
    NotificationType,
    normalize_notification_type,
)

# During a long outage every message can take minutes, so the backlog is bounded.
MAX_QUEUED = 500
MAX_REFERENCES = 1000
SHUTDOWN_SECONDS = 5

# Reentrant, so a caller can store a package and queue its message as one step.
_changed = threading.Condition(threading.RLock())
_jobs = deque()
_sending = False
_worker = None

# Only the worker uses this. A solved package has no row left to read the
# reference from, and its callback may have read the row before it was written.
_references = OrderedDict()


@dataclass(frozen=True)
class _Job:
    package_id: str
    title: str
    is_grab: bool
    send: Callable[[], None]


def hold_queue():
    """Keep a package's later updates behind the message queued in this block."""
    return _changed


def queue_grab_notification(
    shared_state, package_id, title, case, imdb_id=None, source=None
):
    """Queue the first message of a package that is already stored."""

    def send():
        message = {"title": title, "case": case, "imdb_id": imdb_id, "source": source}
        if case != NotificationType.CAPTCHA:
            send_notification(shared_state, **message)
            return
        references = send_tracked_notification(shared_state, **message)
        _keep_references(shared_state, package_id, references)

    _queue(_Job(package_id, title, True, send))


def queue_release_update(shared_state, release, case, package_id, details=None):
    """Queue a solved, failed or disabled update for a package."""
    release = {
        key: release[key]
        for key in ("title", "original_url", "imdb_id", "notifications")
        if key in release
    }

    def send():
        references = _references.get(package_id) or release.get("notifications")
        # The update changes the references, so it gets its own copy.
        release["notifications"] = json.loads(json.dumps(references))
        update_release_notification(shared_state, release, case, details=details)
        if normalize_notification_type(case) == NotificationType.DISABLED:
            _keep_references(shared_state, package_id, release["notifications"])
        else:
            _references.pop(package_id, None)

    _queue(_Job(package_id, release.get("title") or "Unknown", False, send))


def discard_grab_notification(package_id):
    """Drop the unsent first message of a grab that was rolled back."""
    with _changed:
        # An update of an earlier package with the same ID may still wait.
        for job in reversed(_jobs):
            if job.package_id == package_id:
                if job.is_grab:
                    _jobs.remove(job)
                return


def drain_notifications(timeout=SHUTDOWN_SECONDS):
    """Give queued messages a short time to go out before Quasarr exits."""
    with _changed:
        if _changed.wait_for(lambda: not _jobs and not _sending, timeout):
            return True
        count = len(_jobs) + _sending
    warn(translate("Quasarr stopped with unsent notifications: {count}", count=count))
    return False


def _queue(job):
    global _worker
    dropped = None
    with _changed:
        if len(_jobs) >= MAX_QUEUED:
            dropped = _jobs.popleft()
        _jobs.append(job)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(
                target=_work, name="quasarr-notifications", daemon=True
            )
            _worker.start()
        _changed.notify_all()
    if dropped:
        warn(
            translate(
                "Too many notifications are waiting, dropped the oldest one for <y>{title}</y>",
                title=dropped.title,
            )
        )


def _work():
    global _sending
    while True:
        with _changed:
            _changed.wait_for(lambda: _jobs)
            job = _jobs.popleft()
            _sending = True
        try:
            job.send()
        except Exception as e:
            info(
                translate(
                    "Notification error for <y>{title}</y>: {e}", title=job.title, e=e
                )
            )
        finally:
            with _changed:
                _sending = False
                _changed.notify_all()


def _keep_references(shared_state, package_id, references):
    _references.pop(package_id, None)
    if references:
        _references[package_id] = references
        if len(_references) > MAX_REFERENCES:
            _references.popitem(last=False)

    def change(raw):
        data = json.loads(raw)
        if (data.get("notifications") or {}) == (references or {}):
            return raw
        data["notifications"] = references or {}
        return json.dumps(data)

    shared_state.get_db("protected").update_existing(package_id, change)
