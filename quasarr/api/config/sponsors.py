"""Embedded helper authorization and settings."""

import hashlib
import json
import os
import threading
import time
from html import escape

import requests
from bottle import abort, request, response

from quasarr.providers import shared_state
from quasarr.providers.auth import (
    browser_action_token,
    is_auth_enabled,
    require_browser_action,
)
from quasarr.providers.html_templates import render_centered_html
from quasarr.providers.version import get_client_user_agent
from quasarr.storage.config import Config

CLIENT_ID = "Ov23liHMH9Bg5O7qBN9f"
DEVICE_URL = "https://github.com/login/device"
PROVIDERS = {"twocaptcha": "2Captcha", "deathbycaptcha": "DeathByCaptcha"}


class DeviceFlow:
    def __init__(self):
        self.pending = None
        self.lock = threading.Lock()

    @staticmethod
    def _post(path, **data):
        reply = requests.post(
            "https://github.com/login/" + path,
            data={"client_id": CLIENT_ID, **data},
            headers={
                "Accept": "application/json",
                "User-Agent": get_client_user_agent(),
            },
            timeout=10,
            allow_redirects=False,
        )
        reply.raise_for_status()
        return reply.json()

    def start(self):
        payload = self._post("device/code", scope="read:user")
        interval = max(1, int(payload.get("interval", 5)))
        now = time.monotonic()
        self.pending = {
            "device": payload["device_code"],
            "code": payload["user_code"],
            "expires": now + int(payload["expires_in"]),
            "next_poll": now + interval,
            "interval": interval,
        }
        return "Waiting for GitHub authorization."

    def poll(self):
        now = time.monotonic()
        pending = self.pending
        if not pending or now >= pending["expires"]:
            self.pending = None
            return "Authorization expired. Start again."
        if now < pending["next_poll"]:
            return "Waiting for GitHub authorization."
        pending["next_poll"] = now + pending["interval"]
        payload = self._post(
            "oauth/access_token",
            device_code=pending["device"],
            grant_type="urn:ietf:params:oauth:grant-type:device_code",
        )
        token = payload.get("access_token")
        if isinstance(token, str) and token:
            Config("SponsorsHelper").save("github_token", token)
            shared_state.update("helper_active", False)
            self.pending = None
            return "GitHub connected."
        if payload.get("error") == "slow_down":
            pending["interval"] += 5
            pending["next_poll"] += 5
        elif payload.get("error") != "authorization_pending":
            self.pending = None
            return "Authorization ended. Start again."
        return "Waiting for GitHub authorization."


def runtime_settings():
    config = Config("SponsorsHelper")
    settings = {key: config.get(key) or "" for key in ("github_token", *PROVIDERS)}
    settings["revision"] = hashlib.sha256(
        json.dumps(settings, sort_keys=True).encode()
    ).hexdigest()
    return settings


def settings_available():
    return bool(os.environ.get("QUASARR_HELPER_SOCKET")) and is_auth_enabled()


def setup_sponsors_settings(app):
    flow = DeviceFlow()

    def page(action=None):
        if not settings_available():
            abort(404)
        response.set_header("Cache-Control", "no-store")
        config = Config("SponsorsHelper")
        notice = ""
        with flow.lock:
            try:
                if action == "connect":
                    notice = flow.start()
                elif action == "check":
                    notice = flow.poll()
                elif action == "disconnect":
                    flow.pending = None
                    config.delete("github_token")
                    shared_state.update("helper_active", False)
                    notice = "GitHub disconnected."
                elif action in PROVIDERS:
                    if request.forms.get("clear"):
                        config.delete(action)
                    else:
                        value = request.forms.get("credential", "").strip()
                        if value:
                            config.save(action, value)
                if flow.pending and time.monotonic() >= flow.pending["expires"]:
                    flow.pending = None
            except (requests.RequestException, ValueError, TypeError, KeyError):
                notice = "GitHub authorization request failed. Try again."
            code = escape(flow.pending["code"]) if flow.pending else ""

        token = browser_action_token()

        def form(action, fields, label):
            return f"""<form method="post">
                <input type="hidden" name="csrf" value="{token}">
                <input type="hidden" name="action" value="{action}">
                {fields}<button type="submit" data-ui>{escape(label)}</button>
            </form>"""

        connected = bool(config.get("github_token"))
        active = (
            connected
            and shared_state.values.get("helper_active")
            and time.time() - shared_state.values.get("helper_last_seen", 0) < 60
        )
        status = "Active" if active else "Connected" if connected else "Disconnected"
        authorization = (
            f"<p><span data-ui>Enter this code on GitHub</span> "
            f'<strong>{code}</strong> · <a href="{DEVICE_URL}" '
            'target="_blank" rel="noopener noreferrer">GitHub</a></p>'
            + form("check", "", "Check authorization")
            if code
            else form("connect", "", "Sign in to GitHub")
        )
        providers = []
        for key, label in PROVIDERS.items():
            stored = "Saved" if config.get(key) else "Empty"
            providers.append(
                form(
                    key,
                    f'<label>{label} (<span data-ui>{escape(stored)}</span>) <input type="password" '
                    'name="credential" autocomplete="new-password"></label>'
                    '<label><input type="checkbox" name="clear" value="1"> '
                    "<span data-ui>Remove</span></label>",
                    "Save",
                )
            )
        return render_centered_html(f"""
            <script defer src="/static/github-account.js"></script>
            <p><a href="/settings" data-ui>Settings</a></p>
            <section id="github-account">
            <h2 data-ui>GitHub account</h2>
            <p>GitHub · <span data-ui>{escape(status)}</span></p>
            <p role="status" data-ui>{escape(notice)}</p>
            {authorization}
            {form("disconnect", "", "Disconnect GitHub") if connected or code else ""}
            <h3 data-ui>Optional provider credentials</h3>
            {"".join(providers)}
            </section>
        """)

    @app.get("/settings/github")
    def show():
        return page()

    @app.post("/settings/github")
    @require_browser_action
    def update():
        return page(request.forms.get("action"))
