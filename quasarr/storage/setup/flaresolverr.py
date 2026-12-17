# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re

from bottle import Bottle, request, response

from quasarr.constants import FALLBACK_USER_AGENT
from quasarr.i18n import translate
from quasarr.providers import web_server
from quasarr.providers.html_templates import (
    render_fail,
    render_form,
)
from quasarr.providers.log import info
from quasarr.providers.utils import check_flaresolverr
from quasarr.storage.config import Config
from quasarr.storage.setup.common import (
    add_no_cache_headers,
    render_reconnect_success,
    setup_auth,
)
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.setup import flaresolverr_form


def save_flaresolverr_url(shared_state, is_setup=False):
    """Save QuasarrCompanion URL from web UI."""
    url = request.forms.getunicode("url", "").strip()
    config = Config("FlareSolverr")

    if not url:
        config.save("url", "")
        DataBase("skip_flaresolverr").update_store("skipped", "true")
        shared_state.update("user_agent", FALLBACK_USER_AGENT)
        info(translate("QuasarrCompanion URL cleared and setup skipped"))

        if is_setup:
            web_server.finish_setup_step()

        return render_reconnect_success("QuasarrCompanion URL cleared.")

    if not url.startswith("http://") and not url.startswith("https://"):
        url = "http://" + url

    if not re.search(r"/v\d+$", url):
        return render_fail(
            "QuasarrCompanion URL must end with /v1 (or similar version path)."
        )

    if check_flaresolverr(shared_state, url):
        config.save("url", url)
        DataBase("skip_flaresolverr").delete("skipped")

        info(
            translate(
                'QuasarrCompanion connection successful. Using User-Agent: "{user_agent}"',
                user_agent=shared_state.values["user_agent"],
            )
        )
        info(translate('QuasarrCompanion URL configured: "{url}"', url=url))

        if is_setup:
            web_server.finish_setup_step()

        return render_reconnect_success("QuasarrCompanion URL saved successfully!")
    return render_fail("Could not reach QuasarrCompanion!")


def get_flaresolverr_status_data(shared_state):
    """Return QuasarrCompanion configuration status."""
    response.content_type = "application/json"
    skip_db = DataBase("skip_flaresolverr")
    is_skipped = bool(skip_db.retrieve("skipped"))
    current_url = Config("FlareSolverr").get("url") or ""

    is_working = False
    if current_url and not is_skipped:
        is_working = check_flaresolverr(shared_state, current_url)

    return {"skipped": is_skipped, "url": current_url, "working": is_working}


def delete_skip_flaresolverr_preference():
    """Clear skip QuasarrCompanion preference."""
    response.content_type = "application/json"
    DataBase("skip_flaresolverr").delete("skipped")
    info(translate("Skip QuasarrCompanion preference cleared"))
    return {"success": True}


def flaresolverr_form_html(shared_state, is_setup=False):
    skip_db = DataBase("skip_flaresolverr")
    is_skipped = skip_db.retrieve("skipped")
    current_url = Config("FlareSolverr").get("url") or ""

    return flaresolverr_form(current_url, is_skipped, is_setup)


def flaresolverr_config(shared_state):
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    @app.get("/")
    def url_form():
        return render_form(
            "Set QuasarrCompanion URL",
            flaresolverr_form_html(shared_state, is_setup=True),
        )

    @app.get("/skip-success")
    def skip_success():
        return render_reconnect_success(
            "QuasarrCompanion setup skipped. Some sites, including AL, will not work until you set it up in the web UI."
        )

    @app.post("/api/flaresolverr/skip")
    def skip_flaresolverr():
        DataBase("skip_flaresolverr").update_store("skipped", "true")
        shared_state.update("user_agent", FALLBACK_USER_AGENT)
        info(translate("QuasarrCompanion setup skipped by user choice"))
        web_server.finish_setup_step()
        return {"success": True}

    @app.post("/api/flaresolverr")
    def set_flaresolverr_url_route():
        return save_flaresolverr_url(shared_state, is_setup=True)

    info(
        translate(
            '"QuasarrCompanion" URL is required for some sites (like AL). Starting web server for config at: "{external_address}".',
            external_address=shared_state.values["external_address"],
        )
    )
    info(
        translate(
            "Please enter your QuasarrCompanion URL now, or skip to allow Quasarr to launch!"
        )
    )
    return web_server.serve_setup(app)
