# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


import os
import threading

from bottle import Bottle, HTTPResponse, redirect

from quasarr.api.arr import setup_arr_routes
from quasarr.api.captcha import setup_captcha_routes
from quasarr.api.companion import setup_companion_routes
from quasarr.api.config import setup_config
from quasarr.api.config.pages import overview
from quasarr.api.native import setup_native_routes
from quasarr.api.packages import setup_packages_routes
from quasarr.api.statistics import setup_statistics
from quasarr.downloads.packages.import_cleanup import run_import_cleanup
from quasarr.providers import shared_state, web_server
from quasarr.providers.auth import (
    add_auth_hook,
    add_auth_routes,
    audit_route_auth_modes,
    require_browser_action,
)
from quasarr.web.actions import confirm_action


def start_helper_listener():
    """Make the browser startup check available during first-run setup."""
    ready = threading.Event()
    socket_path = os.environ.get("QUASARR_HELPER_SOCKET")
    if socket_path:
        from quasarr_local_ipc import serve

        dispatch_helper = create_helper_dispatch()

        def dispatch(message):
            if not ready.is_set() and (
                message.get("method") != "get"
                or message.get("path") != "/sponsors_helper/api/ping/"
            ):
                return 503, {"error": "Quasarr is starting"}
            return dispatch_helper(message)

        threading.Thread(
            target=serve,
            args=(socket_path, dispatch),
            name="quasarr-helper",
            daemon=True,
        ).start()
    return ready


def get_api(shared_state_dict, shared_state_lock, helper_ready):
    shared_state.set_state(shared_state_dict, shared_state_lock)
    app = create_app()
    threading.Thread(
        target=run_import_cleanup,
        args=(shared_state,),
        name="quasarr-import-cleanup",
        daemon=True,
    ).start()
    helper_ready.set()
    web_server.serve_app(app)


def create_helper_dispatch():
    # Reuse route matching and callbacks without a WSGI server or request context.
    helper = Bottle()
    setup_companion_routes(helper, private=True, local_ipc=True)

    def dispatch(message):
        method = message.get("method")
        path = message.get("path")
        if not isinstance(method, str) or not isinstance(path, str):
            return 400, {"error": "Invalid helper operation"}
        try:
            route, arguments = helper.router.match(
                {"REQUEST_METHOD": method.upper(), "PATH_INFO": path}
            )
            if route.callback.__name__ != "runtime_api":
                arguments["revision"] = message.get("revision")
            if method in {"post", "put", "delete"}:
                arguments["payload"] = message.get("payload")
            result = route.callback(**arguments)
        except HTTPResponse as exc:
            return exc.status_code, exc.body
        if isinstance(result, tuple):
            body, status = result
            return status, body
        return 200, result

    return dispatch


def create_app():
    """Assemble and audit all routes before the listener accepts runtime traffic."""
    app = Bottle()

    # Install auth policy before the route modules are registered.
    add_auth_routes(app)
    add_auth_hook(app)

    setup_arr_routes(app)
    setup_captcha_routes(app)
    setup_config(app, shared_state)
    setup_statistics(app, shared_state)
    setup_packages_routes(app)
    setup_native_routes(app)
    app.get("/", name="index", callback=overview)

    @app.get("/regenerate-api-key")
    def confirm_regeneration():
        return confirm_action(
            "Regenerate API Key?",
            "Are you sure you want to regenerate the API Key? This will invalidate the current key.",
            "Regenerate",
            "/settings/arr-connection",
        )

    @app.post("/regenerate-api-key")
    @require_browser_action
    def regenerate_api_key():
        shared_state.generate_api_key()
        # back to the page that shows the new key, unmasked once
        shared_state.values["fresh_api_key"] = True
        redirect("/settings/arr-connection")

    audit_route_auth_modes(
        app,
        api_key_prefixes=("/api", "/download/"),
    )

    return app
