# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""MX API HTTP with a browser-like TLS fingerprint.

MX's API sits behind Cloudflare that fingerprints the TLS client: plain
python-requests is answered with a 403 block page while curl's handshake
gets through. curl_cffi speaks curl's TLS fingerprint; Chrome impersonation
matches the browser the site expects. When curl_cffi is not installed the
plain requests fallback keeps the source working.
"""

import requests as _plain_requests

try:
    from curl_cffi import requests as _curl_requests
    from curl_cffi.requests import exceptions as _curl_exceptions
except ImportError:  # pragma: no cover - depends on the installation
    _curl_requests = None
    _curl_exceptions = None

IMPERSONATE = "chrome"


class _ApiRequests:
    """A requests-shaped facade that impersonates Chrome when available."""

    HTTPError = _plain_requests.HTTPError

    @staticmethod
    def _run(curl_call, plain_call):
        if _curl_requests is None:
            return plain_call()
        try:
            return curl_call()
        except _curl_exceptions.RequestException as e:
            # Callers catch the requests exception family; keep that contract
            # when the curl transport fails.
            raise _plain_requests.RequestException(str(e)) from e

    @staticmethod
    def get(url, **kwargs):
        kwargs.setdefault("impersonate", IMPERSONATE)
        return _ApiRequests._run(
            lambda: _curl_requests.get(url, **kwargs),
            lambda: _plain_requests.get(url, **kwargs),
        )

    @staticmethod
    def post(url, **kwargs):
        kwargs.setdefault("impersonate", IMPERSONATE)
        return _ApiRequests._run(
            lambda: _curl_requests.post(url, **kwargs),
            lambda: _plain_requests.post(url, **kwargs),
        )


requests = _ApiRequests()
