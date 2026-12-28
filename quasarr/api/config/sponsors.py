"""Embedded helper authorization and settings."""

import hashlib
import json
import os
import threading
import time
from datetime import UTC, datetime
from html import escape

import requests
from bottle import redirect, request, response

from quasarr.providers import shared_state
from quasarr.providers.auth import (
    browser_action_token,
    require_browser_action,
)
from quasarr.providers.html_templates import render_centered_html
from quasarr.providers.version import get_client_user_agent
from quasarr.storage.config import Config
from quasarr.web.settings import _action, _field, group, light, message

CLIENT_ID = "Ov23liHMH9Bg5O7qBN9f"
DEVICE_URL = "https://github.com/login/device"
PROVIDERS = ("twocaptcha", "deathbycaptcha")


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
            shared_state.update("helper_entitlement", {})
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
    return bool(os.environ.get("QUASARR_HELPER_SOCKET"))


def twocaptcha_balance(key):
    """Remaining 2Captcha credits for a stored key, or None when unavailable."""
    try:
        reply = requests.get(
            "https://2captcha.com/res.php",
            params={"key": key, "action": "getbalance", "json": "1"},
            headers={"User-Agent": get_client_user_agent()},
            timeout=10,
        )
        reply.raise_for_status()
        payload = reply.json()
    except (requests.RequestException, ValueError):
        return None
    if payload.get("status") == 1:
        try:
            return f"{float(payload['request']):.2f}"
        except (KeyError, TypeError, ValueError):
            return None
    return None


def vip_expiry(entitlement):
    if not isinstance(entitlement, dict) or entitlement.get("kind") != "vip_guest":
        return None
    timestamp = entitlement.get("expires_at")
    if type(timestamp) not in (int, float):
        return None
    try:
        return datetime.fromtimestamp(timestamp, UTC)
    except (ValueError, OverflowError, OSError):
        return None


def github_status(config=None):
    if config is None:
        config = Config("SponsorsHelper")
    if not config.get("github_token"):
        return "none", "Not signed in", None
    entitlement = shared_state.values.get("helper_entitlement", {})
    expiry = vip_expiry(entitlement)
    if expiry and expiry.timestamp() <= time.time():
        return (
            "warn",
            "Expired on {date}",
            {"date": expiry.date().isoformat()},
        )
    active = shared_state.values.get("helper_active") and (
        time.time() - shared_state.values.get("helper_last_seen", 0) < 60
    )
    if not active:
        return "warn", "Connected", None

    if expiry:
        return (
            "ok",
            "Until {date}",
            {"date": expiry.date().isoformat()},
        )
    kind = entitlement.get("kind")
    if kind in {"owner", "guest"}:
        return "ok", "Permanent", None
    days = entitlement.get("days_left")
    if kind == "contributor" and type(days) is int and days > 0:
        if days == 1:
            return "ok", "1 day left", None
        return "ok", "{days} days left", {"days": days}
    if kind == "monthly_sponsor":
        return "ok", "While Sponsoring Monthly", None
    return "ok", "Active", None


def setup_sponsors_settings(app):
    flow = DeviceFlow()

    def unavailable_page():
        response.set_header("Cache-Control", "no-store")
        response.set_header("Referrer-Policy", "no-referrer")
        return render_centered_html(f"""
<link rel="stylesheet" href="/static/dashboard.css">
<div class="dash groups settings-page" id="github-account">
    <nav class="crumbs" aria-label="Settings">
        <a href="/settings" class="crumb-up"><span aria-hidden="true">‹</span> <span data-ui>Settings</span></a>
    </nav>
    <header class="page-head">
        <h2 class="page-title" data-ui>CAPTCHA solving</h2>
        <p class="page-status">{light("warn")}{message("Needs the official Docker image")}</p>
    </header>
    {message("GitHub sign-in and automatic CAPTCHA solving need the official Quasarr Docker image. They are unavailable in this installation.", tag="p", css="group-note")}
</div>
""")

    def page(action=None):
        if not settings_available():
            return unavailable_page()
        response.set_header("Cache-Control", "no-store")
        response.set_header("Referrer-Policy", "no-referrer")
        config = Config("SponsorsHelper")
        notice = ""
        with flow.lock:
            try:
                if action == "connect":
                    flow.start()
                    redirect("/settings/github", 303)
                elif action == "check":
                    notice = flow.poll()
                elif action == "disconnect":
                    flow.pending = None
                    config.delete("github_token")
                    shared_state.update("helper_active", False)
                    shared_state.update("helper_entitlement", {})
                    notice = "GitHub disconnected."
                elif action == "twocaptcha":
                    if request.forms.get("clear"):
                        config.delete(action)
                    else:
                        value = request.forms.get("credential", "").strip()
                        if value and value != "***":
                            config.save(action, value)
                if flow.pending and time.monotonic() >= flow.pending["expires"]:
                    flow.pending = None
            except (requests.RequestException, ValueError, TypeError, KeyError):
                notice = "GitHub authorization request failed. Try again."
            code = escape(flow.pending["code"]) if flow.pending else ""
            if code and not notice:
                notice = "Waiting for GitHub authorization."

        config = Config("SponsorsHelper")
        token = browser_action_token()

        def form(rows, title, foot="", action="", note=""):
            return f"""<form method="post" action="/settings/github" autocomplete="off">
                <input type="hidden" name="csrf" value="{token}">
                {f'<input type="hidden" name="action" value="{action}">' if action else ""}
                {group(rows, title, foot=foot, note=note)}
            </form>"""

        def submit(action, label, *, danger=False):
            return _action(
                f"github-{action}",
                message(label),
                danger=danger,
                submit=True,
                attributes=f' name="action" value="{action}"',
            )

        state, status, status_values = github_status(config)
        connected = state != "none"
        actions = []
        if code:
            actions.extend(
                [
                    f'<div class="row"><span class="row-label" '
                    f"data-ui>Enter this code on GitHub</span>"
                    f'<code id="github-device-code">{code}</code></div>',
                    f'<div class="row github-device-actions">'
                    f'<button type="button" class="row-button" id="github-device-copy">{message("Copy code")}</button>'
                    f'<a class="row-button github-device-open" href="{DEVICE_URL}" target="_blank" '
                    f'rel="noopener noreferrer">{message("Open GitHub")}</a>'
                    "</div>",
                ]
            )
        elif not connected:
            actions.append(submit("connect", "Sign in to GitHub"))
        if connected or code:
            actions.append(submit("disconnect", "Disconnect GitHub", danger=True))

        stored = "Saved" if config.get("twocaptcha") else "Empty"
        provider_rows = [
            _field(
                "github-twocaptcha-key",
                message("API Key"),
                value="***" if stored == "Saved" else "",
                kind="password",
                extra=' name="credential" autocomplete="new-password"',
            ),
            _action("github-twocaptcha", message("Save"), submit=True),
        ]
        if stored == "Saved":
            provider_rows.append(
                _action(
                    "github-clear-twocaptcha",
                    message("Remove"),
                    danger=True,
                    submit=True,
                    attributes=' name="clear" value="1"',
                )
            )
        provider = form(
            provider_rows,
            "2Captcha",
            f'{message(stored)} · <a id="twocaptcha-key-link" href="https://2captcha.com/" rel="sponsored noopener noreferrer" '
            f'target="_blank">{message("Get a 2Captcha key")}</a>',
            action="twocaptcha",
            note="twocaptcha-balance" if stored == "Saved" else "",
        )
        return render_centered_html(f"""
<link rel="stylesheet" href="/static/dashboard.css">
<script defer src="/static/github-account.js"></script>
<div class="dash groups settings-page">
    <nav class="crumbs" aria-label="Settings">
        <a href="/settings" class="crumb-up"><span aria-hidden="true">‹</span> <span data-ui>Settings</span></a>
    </nav>
    <div id="github-account">
        <header class="page-head">
            <h2 class="page-title" data-ui>CAPTCHA solving</h2>
            <p class="page-status">{light(state)}{message(status, status_values)}</p>
        </header>
        <p class="group-note" role="status" data-ui>{escape(notice)}</p>
        <p class="group-note" id="github-copy-status" role="status"></p>
        {form(actions, "GitHub", foot=message("Quasarr checks your GitHub sign-in for sponsor or contributor access to CAPTCHA solving."))}
    </div>
    {provider}
</div>
""")

    @app.get("/settings/github")
    def show():
        return page()

    @app.post("/settings/github")
    @require_browser_action
    def update():
        return page(request.forms.get("action"))

    @app.get("/settings/github/balance")
    def twocaptcha_credits():
        response.set_header("Cache-Control", "no-store")
        response.set_header("Referrer-Policy", "no-referrer")
        if not settings_available():
            return {"available": False}
        key = Config("SponsorsHelper").get("twocaptcha")
        if not key:
            return {"available": False}
        balance = twocaptcha_balance(key)
        if balance is None:
            return {"available": False}
        return {"available": True, "credits": balance}
