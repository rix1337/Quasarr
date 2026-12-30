# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
import os
import signal
import threading
import time

from bottle import redirect, request, response

from quasarr.api.config.custom_sources import setup_custom_source_routes
from quasarr.api.config.pages import (
    categories_ui,
    settings_section,
    settings_status_api,
    settings_ui,
)
from quasarr.api.config.sponsors import setup_sponsors_settings
from quasarr.i18n import translate
from quasarr.providers.auth import require_api_key
from quasarr.providers.log import info
from quasarr.storage.categories import (
    add_custom_search_category,
    add_download_category,
    delete_download_category,
    delete_search_category,
    update_download_category_mirrors,
    update_search_category_sources,
)
from quasarr.storage.setup import (
    check_credentials,
    disconnect_jdownloader,
    get_crypter_settings_data,
    get_notification_settings_data,
    get_radarr_settings_data,
    get_sonarr_settings_data,
    get_timeout_slow_mode_settings_data,
    import_hostnames_from_url,
    save_crypter_settings,
    save_jdownloader_settings,
    save_notification_settings,
    save_radarr_settings,
    save_sonarr_settings,
    save_timeout_slow_mode_settings,
    send_notification_test,
    verify_jdownloader_credentials,
)
from quasarr.storage.setup.custom_sources import setup_custom_source_pages
from quasarr.storage.setup.downloader import downloader_status, save_downloader_settings
from quasarr.storage.setup.sites import setup_site_routes, sites_page
from quasarr.web.help import render_help


def setup_config(app, shared_state):
    setup_custom_source_routes(app, shared_state)
    setup_custom_source_pages(app)

    @app.get("/api/hostname-issues")
    @require_api_key
    def get_hostname_issues_api():
        response.content_type = "application/json"
        from quasarr.providers.hostname_issues import get_all_hostname_issues

        return {"issues": get_all_hostname_issues()}

    setup_site_routes(app, shared_state)

    @app.get("/sites")
    def sites_ui():
        return sites_page(shared_state)

    app.get(
        "/help",
        callback=lambda: render_help(shared_state.values["config"]("Hostnames")),
    )
    app.get("/settings", callback=settings_ui)
    setup_sponsors_settings(app)
    app.get("/settings/<slug>", callback=settings_section)

    @app.get("/api/settings/status")
    @require_api_key
    def settings_status_route():
        return settings_status_api()

    @app.get("/hostnames")
    def hostnames_redirect():
        redirect("/sites")

    @app.post("/api/hostnames/check-credentials/<shorthand>")
    @require_api_key
    def check_credentials_api(shorthand):
        return check_credentials(shared_state, shorthand)

    @app.post("/api/hostnames/import-url")
    @require_api_key
    def import_hostnames_route():
        return import_hostnames_from_url()

    @app.post("/api/restart")
    @require_api_key
    def restart_quasarr():
        """Restart Quasarr. In Docker with the restart loop, exit(0) triggers restart."""
        response.content_type = "application/json"
        info(translate("Restart requested via web UI"))

        def delayed_exit():
            time.sleep(0.5)
            # Send SIGINT to main process - triggers KeyboardInterrupt handler
            os.kill(os.getpid(), signal.SIGINT)

        threading.Thread(target=delayed_exit, daemon=True).start()
        return {"success": True, "message": "Restarting..."}

    @app.get("/api/downloader/status")
    @require_api_key
    def downloader_status_api():
        return downloader_status(shared_state)

    @app.post("/api/downloader/settings")
    @require_api_key
    def save_downloader_api():
        return save_downloader_settings(shared_state)

    @app.post("/api/jdownloader/verify")
    @require_api_key
    def verify_jdownloader_api():
        return verify_jdownloader_credentials(shared_state)

    @app.post("/api/jdownloader/save")
    @require_api_key
    def save_jdownloader_api():
        return save_jdownloader_settings(shared_state, is_setup=False)

    @app.post("/api/jdownloader/disconnect")
    @require_api_key
    def disconnect_jdownloader_api():
        return disconnect_jdownloader(shared_state)

    @app.get("/api/notifications/settings")
    @require_api_key
    def get_notification_settings_api():
        return get_notification_settings_data(shared_state)

    @app.post("/api/notifications/settings")
    @require_api_key
    def save_notification_settings_api():
        return save_notification_settings(shared_state)

    @app.post("/api/notifications/test")
    @require_api_key
    def send_notification_test_api():
        return send_notification_test(shared_state)

    @app.get("/api/radarr/settings")
    @require_api_key
    def get_radarr_settings_api():
        return get_radarr_settings_data(shared_state)

    @app.post("/api/radarr/settings")
    @require_api_key
    def save_radarr_settings_api():
        return save_radarr_settings(shared_state)

    @app.get("/api/sonarr/settings")
    @require_api_key
    def get_sonarr_settings_api():
        return get_sonarr_settings_data(shared_state)

    @app.post("/api/sonarr/settings")
    @require_api_key
    def save_sonarr_settings_api():
        return save_sonarr_settings(shared_state)

    @app.get("/api/timeouts/settings")
    @require_api_key
    def get_timeout_slow_mode_settings_api():
        return get_timeout_slow_mode_settings_data(shared_state)

    @app.post("/api/timeouts/settings")
    @require_api_key
    def save_timeout_slow_mode_settings_api():
        return save_timeout_slow_mode_settings(shared_state)

    @app.get("/api/crypters/settings")
    @require_api_key
    def get_crypter_settings_api():
        return get_crypter_settings_data(shared_state)

    @app.post("/api/crypters/settings")
    @require_api_key
    def save_crypter_settings_api():
        return save_crypter_settings(shared_state)

    app.get("/categories", callback=categories_ui)

    @app.post("/api/categories")
    @require_api_key
    def add_category_api():
        response.content_type = "application/json"
        try:
            data = request.json
            name = data.get("name")
            success, message = add_download_category(name)
            return {"success": success, "message": message}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @app.post("/api/categories_search")
    @require_api_key
    def add_search_category_api():
        response.content_type = "application/json"
        try:
            data = request.json
            base_type = data.get("base_type")
            success, message = add_custom_search_category(base_type)
            return {"success": success, "message": message}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @app.post("/api/categories/<name>/mirrors")
    @require_api_key
    def update_category_mirrors_api(name):
        response.content_type = "application/json"
        try:
            data = request.json
            mirrors = data.get("mirrors", [])
            success, message = update_download_category_mirrors(name, mirrors)
            return {"success": success, "message": message}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @app.post("/api/categories_search/<cat_id>/search_sources")
    @require_api_key
    def update_search_category_sources_api(cat_id):
        response.content_type = "application/json"
        try:
            data = request.json
            search_sources = data.get("search_sources", [])
            success, message = update_search_category_sources(cat_id, search_sources)
            return {"success": success, "message": message}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @app.delete("/api/categories/<name>")
    @require_api_key
    def delete_category_api(name):
        response.content_type = "application/json"
        try:
            success, message = delete_download_category(name)
            return {"success": success, "message": message}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @app.delete("/api/categories_search/<cat_id>")
    @require_api_key
    def delete_search_category_api(cat_id):
        response.content_type = "application/json"
        try:
            success, message = delete_search_category(cat_id)
            return {"success": success, "message": message}
        except Exception as e:
            return {"success": False, "message": str(e)}
