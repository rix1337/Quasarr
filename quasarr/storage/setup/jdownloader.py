# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from bottle import request, response

from quasarr.downloads.backends.config import selected_backend
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.providers import web_server
from quasarr.providers.html_templates import (
    render_fail,
)
from quasarr.storage.config import Config
from quasarr.web.setup import render_reconnect_success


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
        if not is_setup and request.json and request.json.get("restore"):
            return _restore_jdownloader(username, password, device)

        if shared_state.set_device(username, password, device):
            config = Config("JDownloader")
            config.save_many({"user": username, "password": password, "device": device})

            if is_setup:
                Config("Downloader", create=False).save("backend", "jdownloader")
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


def _restore_jdownloader(username, password, device):
    """Undo a disconnect. JDownloader may be off, so the worker connects to it later."""
    Config("JDownloader").save_many(
        {"user": username, "password": password, "device": device}
    )
    response.content_type = "application/json"
    return {"success": True}


def disconnect_jdownloader(shared_state):
    """Forget the saved account and device, so Quasarr stops contacting JDownloader."""
    response.content_type = "application/json"
    with selection_lock:
        if selected_backend(shared_state) == "jdownloader":
            response.status = 409
            return {"success": False}
        Config("JDownloader").save_many({"user": "", "password": "", "device": ""})
    shared_state.update("device", False)
    return {"success": True}
