"""Unix-socket transport for the embedded browser."""

import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import quote, urlsplit

from quasarr.constants import BROWSER_SOLVER_QUEUE_SECONDS
from quasarr.i18n import translate
from quasarr.providers.hostname_issues import BrowserBusyError
from quasarr.providers.log import warn

# Commands that launch or drive a browser and so wait for one of its slots.
_QUEUED_COMMANDS = frozenset({"request.get", "request.post", "sessions.create"})

_browser_hostnames_lock = threading.Lock()
_browser_hostnames_pushed = None

# Sources answer a failed request with an empty result. This keeps what they
# leave out: that a release or search was not tried rather than not found.
_busy_errors = ContextVar("browser_busy_errors", default=None)


@contextmanager
def track_browser_busy():
    """Remember for one operation whether the browser turned a request away."""
    token = _busy_errors.set([])
    try:
        yield
    finally:
        _busy_errors.reset(token)


def browser_was_busy():
    """The tracked operation's BrowserBusyError, or None."""
    return next(iter(_busy_errors.get() or ()), None)


def _raise_browser_busy(payload):
    host = (urlsplit(payload.get("url") or "").hostname or "").lower()
    if host:
        site = next(
            (
                shorthand
                for name, shorthand in (_browser_hostnames_pushed or {}).items()
                if host == name or host.endswith("." + name)
            ),
            host,
        )
        warn(
            translate(
                "The browser is busy, so a request to {site} was skipped. Try again in a moment.",
                site=site,
            )
        )
    else:
        warn(
            translate("The browser is busy with other requests. Try again in a moment.")
        )
    error = BrowserBusyError()
    if (errors := _busy_errors.get()) is not None:
        errors.append(error)
    raise error


def embedded_solver_url():
    path = os.environ.get("QUASARR_BROWSER_SOCKET")
    if path:
        return f"unix+json://{quote(path, safe='')}/command"
    return None


def _hostname_shorthands():
    """The configured hostname → shorthand map for the embedded browser log."""
    from quasarr.search.sources.helpers import get_hostnames
    from quasarr.storage.config import Config

    config = Config("Hostnames")
    mapping = {}
    for shorthand in get_hostnames():
        hostname = (config.get(shorthand) or "").strip().lower()
        if hostname:
            mapping[hostname] = shorthand.upper()
    return mapping


def _push_hostname_shorthands():
    """Relay the current hostname → shorthand map to the embedded browser.

    Called before each browser command and skipped while the map is unchanged, so
    a hostname edited at runtime reaches the browser's log on the next request.
    """
    path = os.environ.get("QUASARR_BROWSER_SOCKET")
    if not path:
        return
    global _browser_hostnames_pushed
    mapping = _hostname_shorthands()
    with _browser_hostnames_lock:
        if mapping == _browser_hostnames_pushed:
            return
    from quasarr_local_ipc import request

    base = f"unix+json://{quote(path, safe='')}"
    try:
        request("post", base + "/hostnames", json={"hostnames": mapping}, timeout=2)
    except Exception:
        return
    with _browser_hostnames_lock:
        _browser_hostnames_pushed = mapping


def solver_request(url, *, method="post", **kwargs):
    if not url.startswith("unix+json://"):
        raise ValueError("The browser solver requires a Unix socket URL")

    from quasarr_local_ipc import request

    _push_hostname_shorthands()
    payload = kwargs.get("json") or {}
    if payload.get("cmd") in _QUEUED_COMMANDS:
        # The browser starts the command's own timeout once a slot is free, and
        # drops it unsolved when none was free by the time we stop waiting.
        kwargs["json"] = {
            **payload,
            "queueTimeout": BROWSER_SOLVER_QUEUE_SECONDS * 1000,
        }
        kwargs["timeout"] += BROWSER_SOLVER_QUEUE_SECONDS
    response = request(method, url, **kwargs)
    if response.status_code == 429:
        _raise_browser_busy(payload)
    return response
