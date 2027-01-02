# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from urllib.parse import urlparse

import requests
from bottle import Bottle, request, response

import quasarr.providers.sessions.al
import quasarr.providers.sessions.bx
import quasarr.providers.sessions.dd
import quasarr.providers.sessions.dl
import quasarr.providers.sessions.nx
from quasarr.constants import (
    SEARCH_CAT_BOOKS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_CAT_SHOWS_ANIME,
    SEARCH_CAT_SHOWS_DOCUMENTARY,
    SESSION_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.i18n import translate
from quasarr.providers import web_server
from quasarr.providers.html_templates import (
    render_fail,
    render_success,
)
from quasarr.providers.log import info
from quasarr.providers.public_http import public_http_session
from quasarr.providers.shared_state import extract_valid_hostname
from quasarr.providers.utils import extract_allowed_keys, extract_kv_pairs
from quasarr.providers.version import get_client_user_agent
from quasarr.storage.config import Config
from quasarr.storage.setup.common import (
    add_no_cache_headers,
    render_reconnect_success,
    setup_auth,
)
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.help import render_sites_help
from quasarr.web.setup import credentials_page

_CATEGORY_CHIP_ORDER = (
    (SEARCH_CAT_MOVIES, "MOVIES", "Movies"),
    (SEARCH_CAT_SHOWS, "SHOWS", "TV"),
    (SEARCH_CAT_SHOWS_ANIME, "SHOWS_ANIME", "Anime"),
    (SEARCH_CAT_SHOWS_DOCUMENTARY, "SHOWS_DOCUMENTARY", "Docs"),
    (SEARCH_CAT_MUSIC, "MUSIC", "Music"),
    (SEARCH_CAT_BOOKS, "BOOKS", "Books"),
)

_LANGUAGE_LABELS = {
    "en": "English",
    "de": "German",
    "fr": "French",
}
_MAX_HOSTNAME_IMPORT_BYTES = 1024 * 1024


def check_credentials(shared_state, shorthand):
    response.content_type = "application/json"
    try:
        data = request.json
        user = data.get("user")
        password = data.get("password")

        sh_lower = shorthand.lower()
        section = "JUNKIES" if sh_lower in ["dj", "sj"] else shorthand.upper()
        config = Config(section)
        old_user = config.get("user")
        old_password = config.get("password")

        config.save("user", user)
        config.save("password", password)

        success = False
        if sh_lower == "al":
            if quasarr.providers.sessions.al.create_and_persist_session(shared_state):
                success = True
                message = "Session valid!"
            else:
                message = "Session check failed (check logs)"
        elif sh_lower == "bx":
            if quasarr.providers.sessions.bx.create_and_persist_session(shared_state):
                success = True
                message = "Session valid!"
            else:
                message = "Session check failed (check logs)"
        elif sh_lower == "dd":
            if quasarr.providers.sessions.dd.create_and_persist_session(shared_state):
                success = True
                message = "Session valid!"
            else:
                message = "Session check failed (check logs)"
        elif sh_lower == "dl":
            if quasarr.providers.sessions.dl.create_and_persist_session(shared_state):
                success = True
                message = "Session valid!"
            else:
                message = "Session check failed (check logs)"
        elif sh_lower == "nx":
            if quasarr.providers.sessions.nx.create_and_persist_session(shared_state):
                success = True
                message = "Session valid!"
            else:
                message = "Session check failed (check logs)"
        elif sh_lower in ["dj", "sj"]:
            success = True
            message = "Credentials saved"
        else:
            success = True
            message = "Credentials saved"

        if success:
            DataBase("skip_login").delete(sh_lower)
            if sh_lower == "dj":
                DataBase("skip_login").delete("sj")
            elif sh_lower == "sj":
                DataBase("skip_login").delete("dj")
        else:
            config.save("user", old_user)
            config.save("password", old_password)

        return {"success": success, "message": message}

    except Exception as e:
        return {"success": False, "message": str(e)}


def import_hostnames_from_url():
    """Fetch URL and parse hostnames, return JSON for JS to populate fields."""
    response.content_type = "application/json"
    try:
        data = request.json
        url = data.get("url", "").strip()

        if not url:
            return {"success": False, "error": "No URL provided"}

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return {"success": False, "error": "Invalid URL format"}

        try:
            with (
                public_http_session() as session,
                session.get(
                    url,
                    timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
                    headers={"User-Agent": get_client_user_agent()},
                    stream=True,
                ) as resp,
            ):
                resp.raise_for_status()
                content_bytes = bytearray()
                for chunk in resp.iter_content(64 * 1024):
                    content_bytes.extend(chunk)
                    if len(content_bytes) > _MAX_HOSTNAME_IMPORT_BYTES:
                        return {
                            "success": False,
                            "error": "Hostname list is larger than 1 MB",
                        }
                content = content_bytes.decode(
                    resp.encoding or "utf-8", errors="replace"
                )
        except requests.RequestException as e:
            info(translate("Failed to fetch hostnames URL: {e}", e=e))
            return {
                "success": False,
                "error": "Failed to fetch URL. Check the console log for details.",
            }

        allowed_keys = extract_allowed_keys(Config._DEFAULT_CONFIG, "Hostnames")
        results = extract_kv_pairs(content, allowed_keys)

        if not results:
            return {
                "success": False,
                "error": "No hostnames found in the provided URL",
            }

        valid_hostnames = {}
        invalid_hostnames = {}
        for shorthand, hostname in results.items():
            domain_check = extract_valid_hostname(hostname, shorthand)
            domain = domain_check.get("domain")
            if domain:
                valid_hostnames[shorthand] = domain
            else:
                invalid_hostnames[shorthand] = {
                    "hostname": hostname,
                    "error": domain_check.get("error") or "Not a valid address",
                    "error_args": domain_check.get("error_args") or {},
                }

        if not valid_hostnames:
            return {
                "success": False,
                "error": "No valid hostnames found in the provided URL",
                "errors": invalid_hostnames,
            }

        return {
            "success": True,
            "hostnames": valid_hostnames,
            "errors": invalid_hostnames,
        }

    except Exception as e:
        return {"success": False, "error": f"Error: {str(e)}"}


def hostnames_config(shared_state):
    app = Bottle()
    app.config["quasarr.parallel_previews"] = True
    add_no_cache_headers(app)
    setup_auth(app)

    from quasarr.storage.setup.custom_sources import setup_custom_source_pages
    from quasarr.storage.setup.sites import setup_site_routes, sites_page

    @app.get("/")
    def sites_form():
        return sites_page(shared_state, onboarding=True)

    # The sites page links to the guide there.
    app.get("/help", callback=render_sites_help)

    setup_site_routes(app, shared_state, onboarding=True)
    from quasarr.api.config.custom_sources import setup_custom_source_routes

    setup_custom_source_routes(app, shared_state)
    setup_custom_source_pages(app, onboarding=True)
    from quasarr.api.captcha.custom_userscript import setup_custom_userscript_route

    setup_custom_userscript_route(app)

    @app.post("/api/hostnames/import-url")
    def import_hostnames_route():
        return import_hostnames_from_url()

    @app.post("/api/hostnames/check-credentials/<shorthand>")
    def check_credentials_route(shorthand):
        return check_credentials(shared_state, shorthand)

    info(
        translate(
            'No sites added yet. Add one at: "{external_address}".',
            external_address=shared_state.values["external_address"],
        )
    )
    return web_server.serve_setup(app)


def hostname_credentials_config(shared_state, shorthand, domain):
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    shorthand = shorthand.upper()

    @app.get("/")
    def credentials_form():
        return credentials_page(shorthand, domain)

    @app.get("/skip-success")
    def skip_success():
        return render_reconnect_success(
            "Sign-in skipped. You can sign in later on the Sites page.",
            detail=shorthand,
        )

    @app.post("/api/credentials/<sh>/skip")
    def skip_credentials(sh):
        if sh.upper() != shorthand:
            response.status = 409
            return {"success": False, "error": "This setup step has changed."}
        sh_lower = sh.lower()
        DataBase("skip_login").update_store(sh_lower, "true")
        if sh_lower == "dj":
            DataBase("skip_login").update_store("sj", "true")
        elif sh_lower == "sj":
            DataBase("skip_login").update_store("dj", "true")
        info(translate('Login for "{sh}" skipped by user choice', sh=sh))
        web_server.finish_setup_step()
        return {"success": True}

    @app.post("/api/credentials/<sh>")
    def set_credentials(sh):
        if sh.upper() != shorthand:
            response.status = 409
            return render_fail(
                "This setup step has changed. Return to setup to continue."
            )
        if web_server.setup_step_finished():
            return render_success("These credentials are already being processed.", 5)

        user = request.forms.getunicode("user")
        password = request.forms.getunicode("password")
        sh_lower = sh.lower()
        section = "JUNKIES" if sh_lower in ["dj", "sj"] else sh.upper()
        config = Config(section)

        error_message = "User and Password wrong or empty!"
        if user and password:
            config.save("user", user)
            config.save("password", password)

            DataBase("skip_login").delete(sh_lower)
            if sh_lower == "dj":
                DataBase("skip_login").delete("sj")
            elif sh_lower == "sj":
                DataBase("skip_login").delete("dj")

            if sh_lower == "al":
                error_message = "Check your login details and try again."
                if quasarr.providers.sessions.al.create_and_persist_session(
                    shared_state
                ):
                    web_server.finish_setup_step()
                    return render_reconnect_success("Credentials set", detail=shorthand)
            elif sh_lower == "bx":
                if quasarr.providers.sessions.bx.create_and_persist_session(
                    shared_state
                ):
                    web_server.finish_setup_step()
                    return render_reconnect_success("Credentials set", detail=shorthand)
            elif sh_lower == "dd":
                if quasarr.providers.sessions.dd.create_and_persist_session(
                    shared_state
                ):
                    web_server.finish_setup_step()
                    return render_reconnect_success("Credentials set", detail=shorthand)
            elif sh_lower == "dl":
                if quasarr.providers.sessions.dl.create_and_persist_session(
                    shared_state
                ):
                    web_server.finish_setup_step()
                    return render_reconnect_success("Credentials set", detail=shorthand)
            elif sh_lower == "nx":
                if quasarr.providers.sessions.nx.create_and_persist_session(
                    shared_state
                ):
                    web_server.finish_setup_step()
                    return render_reconnect_success("Credentials set", detail=shorthand)
            elif sh_lower in ["dj", "sj"]:
                web_server.finish_setup_step()
                return render_reconnect_success("Credentials set", detail=shorthand)
            else:
                return render_fail(f"Unknown site shorthand! ({sh})")

        config.save("user", "")
        config.save("password", "")
        return render_fail(error_message)

    info(
        translate(
            '"{shorthand}" credentials required to access download links. Starting web server for config at: "{external_address}".',
            shorthand=shorthand.lower(),
            external_address=shared_state.values["external_address"],
        )
    )
    info(translate("If needed register here: 'https://{domain}'", domain=domain))
    info(
        translate(
            "Please set your credentials now, or skip to allow Quasarr to launch!"
        )
    )
    return web_server.serve_setup(app)
