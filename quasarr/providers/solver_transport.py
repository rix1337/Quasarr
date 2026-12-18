"""Transport for the embedded browser and native external solver."""

import os
from urllib.parse import quote

import requests


def embedded_solver_url():
    path = os.environ.get("QUASARR_BROWSER_SOCKET")
    if path:
        return f"unix+json://{quote(path, safe='')}/command"
    return None


def solver_request(url, *, method="post", **kwargs):
    if url.startswith("unix+json://"):
        from quasarr_local_ipc import request

        return request(method, url, **kwargs)
    return getattr(requests, method)(url, **kwargs)
