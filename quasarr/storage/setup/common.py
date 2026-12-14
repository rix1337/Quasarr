# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from bottle import response

from quasarr.providers.auth import add_auth_hook, add_auth_routes
from quasarr.web.setup import render_reconnect_success


def add_no_cache_headers(app):
    """Add hooks to prevent browser caching of setup pages."""

    @app.hook("after_request")
    def set_no_cache():
        response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
        response.set_header("Pragma", "no-cache")
        response.set_header("Expires", "0")


def setup_auth(app):
    """Add authentication to setup app if enabled."""
    add_auth_routes(app)
    add_auth_hook(app)


__all__ = [
    "add_no_cache_headers",
    "render_reconnect_success",
    "setup_auth",
]
