# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from bottle import Bottle, request, response

from quasarr.i18n import translate
from quasarr.providers import web_server
from quasarr.providers.html_templates import (
    render_fail,
)
from quasarr.providers.log import info
from quasarr.storage.config import Config
from quasarr.storage.setup.common import (
    add_no_cache_headers,
    render_reconnect_success,
    setup_auth,
)
from quasarr.web.setup import device_page


def verify_jdownloader_credentials(shared_state):
    """Verify JDownloader credentials and return devices."""
    response.content_type = "application/json"
    try:
        data = request.json
        username = data.get("user")
        password = data.get("pass")

        devices = shared_state.get_devices(username, password)
        device_names = []
        if devices:
            for device in devices:
                device_names.append(device["name"])

        if device_names:
            return {"success": True, "devices": device_names}
        return {
            "success": False,
            "message": "No devices found or invalid credentials",
        }
    except Exception as e:
        return {"success": False, "message": str(e)}


def save_jdownloader_settings(shared_state, is_setup=False):
    """Save JDownloader settings."""
    if request.json:
        username = request.json.get("user")
        password = request.json.get("pass")
        device = request.json.get("device")
    else:
        username = request.forms.getunicode("user")
        password = request.forms.getunicode("pass")
        device = request.forms.getunicode("device")

    if username and password and device:
        if shared_state.set_device(username, password, device):
            config = Config("JDownloader")
            config.save("user", username)
            config.save("password", password)
            config.save("device", device)

            if is_setup:
                web_server.finish_setup_step()
                return render_reconnect_success("Credentials set")

            response.content_type = "application/json"
            return {
                "success": True,
                "message": "JDownloader configured successfully",
            }

        if is_setup:
            return render_fail("Could not connect to selected device!")

        response.content_type = "application/json"
        return {
            "success": False,
            "message": "Could not connect to selected device",
        }

    if is_setup:
        return render_fail("Could not set credentials!")

    response.content_type = "application/json"
    return {"success": False, "message": "Missing required fields"}


def jdownloader_config(shared_state):
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    @app.get("/")
    def jd_form():
        return device_page()

    @app.post("/api/verify_jdownloader")
    def verify_jdownloader():
        return verify_jdownloader_credentials(shared_state)

    @app.post("/api/store_jdownloader")
    def store_jdownloader():
        return save_jdownloader_settings(shared_state, is_setup=True)

    info(
        translate(
            'My-JDownloader-Credentials not set. Starting web server for config at: "{external_address}".',
            external_address=shared_state.values["external_address"],
        )
    )
    info(
        translate(
            "If needed register here: 'https://my.jdownloader.org/login.html#register'"
        )
    )
    info(translate("Please set your credentials now, to allow Quasarr to launch!"))
    return web_server.serve_setup(app)
