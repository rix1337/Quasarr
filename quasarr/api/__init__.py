# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from bottle import Bottle, redirect

from quasarr.api.arr import setup_arr_routes
from quasarr.api.captcha import setup_captcha_routes
from quasarr.api.config import setup_config
from quasarr.api.config.pages import overview
from quasarr.api.packages import setup_packages_routes
from quasarr.api.sponsors_helper import setup_sponsors_helper_routes
from quasarr.api.statistics import setup_statistics
from quasarr.providers import shared_state, web_server
from quasarr.providers.auth import (
    add_auth_hook,
    add_auth_routes,
    audit_route_auth_modes,
    require_browser_action,
)
from quasarr.web.actions import confirm_action


def get_api(shared_state_dict, shared_state_lock):
    shared_state.set_state(shared_state_dict, shared_state_lock)

    web_server.serve_app(create_app())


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
    setup_sponsors_helper_routes(app)
    setup_packages_routes(app)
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
        api_key_prefixes=("/api", "/download/", "/sponsors_helper/api/"),
    )

    return app
