# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""MX API HTTP through the embedded browser.

MX's API sits behind Cloudflare that fingerprints the TLS client: plain
python-requests is answered with a 403 block page. The runtime browser (the
FlareSolverr-based solver of the official Docker image) presents the
handshake the site expects. The facade routes GET and POST through it.

POSTs run as fetch() inside a page on the site origin: the solver's bare
request.post sends no page context, so the API sees "null" as origin and
rejects it with a CORS error.
"""

import json as _json
from urllib.parse import urlencode, urlsplit

from requests import HTTPError

from quasarr.providers.cloudflare import (
    BrowserSolverResponse,
    browser_solver_get,
)


def _with_query(url, params):
    if not params:
        return url
    return f"{url}?{urlencode(params)}"


def _site_origin(url):
    """The site page whose origin the API's CORS check accepts."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if host.startswith("api."):
        host = host[len("api.") :]
    return f"{parts.scheme}://{host}/"


class _ApiRequests:
    """A requests-shaped facade that routes through the embedded browser."""

    HTTPError = HTTPError

    @staticmethod
    def get(shared_state, url, params=None, headers=None, timeout=None, **kwargs):
        return browser_solver_get(
            shared_state, _with_query(url, params), timeout=timeout
        )

    @staticmethod
    def post(
        shared_state,
        url,
        params=None,
        json=None,
        headers=None,
        timeout=None,
        **kwargs,
    ):
        full_url = _with_query(url, params)
        script = (
            "return (async () => {"
            f"const r = await fetch({_json.dumps(full_url)}, "
            "{method: 'POST', headers: {'Content-Type': 'application/json'}, "
            f"body: JSON.stringify({_json.dumps(json)})}});"
            "const text = await r.text();"
            "return JSON.stringify({status: r.status, text: text});"
            "})();"
        )
        response = browser_solver_get(
            shared_state, _site_origin(full_url), timeout=timeout, execute_js=script
        )
        payload = _json.loads(response.execute_js_result or "{}")
        return BrowserSolverResponse(
            url=full_url,
            status_code=payload.get("status", 200),
            headers={},
            text=payload.get("text", ""),
        )


requests = _ApiRequests()
