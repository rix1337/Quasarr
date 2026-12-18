"""Transport for the embedded browser and native external solver."""

import os
import threading
from urllib.parse import quote

import requests

_browser_hostnames_lock = threading.Lock()
_browser_hostnames_pushed = None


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
    if url.startswith("unix+json://"):
        _push_hostname_shorthands()
        from quasarr_local_ipc import request

        return request(method, url, **kwargs)
    return getattr(requests, method)(url, **kwargs)
