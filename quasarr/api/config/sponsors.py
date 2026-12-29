"""Embedded helper authorization and settings."""

import hashlib
import json
import os
import threading
import time
from datetime import UTC, datetime
from html import escape

import requests
from bottle import abort, redirect, request, response

from quasarr.providers import shared_state
from quasarr.providers.auth import (
    browser_action_token,
    require_browser_action,
)
from quasarr.providers.html_templates import render_centered_html
from quasarr.providers.twocaptcha import (
    cached_account,
    refresh_account,
    remember_account,
    request_account,
)
from quasarr.providers.version import get_client_user_agent
from quasarr.storage.config import Config
from quasarr.web.settings import _action, _field, group, light, message

CLIENT_ID = "Ov23liHMH9Bg5O7qBN9f"
DEVICE_URL = "https://github.com/login/device"
PROVIDERS = ("twocaptcha", "deathbycaptcha")
TWOCAPTCHA_REFERRAL_URL = "https://2captcha.com/?from=27506687"
TWOCAPTCHA_LINK_PATH = "/go/2c"
REFERRAL_LINKS = {
    "2c": TWOCAPTCHA_REFERRAL_URL,
    "ls": "https://linksnappy.com/?ref=397097",
    "dl": "https://debrid-link.com/id/EuXk5",
}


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


# What stops automatic solving, or soon will: light, status line, alert, link text
SOLVING_PROBLEMS = {
    "missing": (
        "error",
        "Blocked · No 2Captcha key",
        "Automatic CAPTCHA solving is blocked. Add a valid 2Captcha key to continue.",
        "Get a 2Captcha key",
    ),
    "invalid": (
        "error",
        "Blocked · Invalid 2Captcha key",
        "Automatic CAPTCHA solving is blocked. 2Captcha rejected your API key. Save a valid one.",
        "Get a 2Captcha key",
    ),
    "empty": (
        "error",
        "Blocked · 2Captcha balance {balance}",
        "Automatic CAPTCHA solving is blocked. Your 2Captcha balance is {balance}. Top it up to continue.",
        "Top up 2Captcha",
    ),
    "low": (
        "warn",
        "2Captcha balance low · {balance}",
        "Your 2Captcha balance is low: {balance}. Top it up before automatic CAPTCHA solving stops.",
        "Top up 2Captcha",
    ),
}
BALANCE_LINES = {
    "ok": ("", "2Captcha balance: {balance}"),
    "low": ("warn", "2Captcha balance: {balance}"),
    "empty": ("error", "2Captcha balance: {balance}"),
    "invalid": ("error", "2Captcha rejected this API key."),
    "unknown": ("", "The 2Captcha balance is currently unavailable."),
}


def _balance_values(balance):
    return {"balance": balance} if balance else None


def _solving_problem(config):
    """The 2Captcha problem of an account that may solve automatically, else None."""
    if not settings_available():
        return None
    state, key, _ = github_status(config)
    # Without access a balance changes nothing, and a stored DeathByCaptcha token still solves.
    if state == "none" or key == "Expired on {date}" or config.get("deathbycaptcha"):
        return None
    account, balance = cached_account(config.get("twocaptcha"))
    if account not in SOLVING_PROBLEMS:
        return None
    return SOLVING_PROBLEMS[account], _balance_values(balance)


def solving_status(config=None):
    """State, message and values of automatic solving: its 2Captcha problem before its access."""
    if config is None:
        config = Config("SponsorsHelper")
    problem = _solving_problem(config)
    if not problem:
        return github_status(config)
    (state, key, _, _), values = problem
    return state, key, values


def solving_alert(config=None):
    if config is None:
        config = Config("SponsorsHelper")
    problem = _solving_problem(config)
    if not problem:
        return None
    (state, _, key, action), values = problem
    return {"state": state, "key": key, "values": values, "action": action}


def solving_blocked():
    alert = solving_alert()
    return bool(alert and alert["state"] == "error")


def twocaptcha_link(label):
    return (
        f'<a data-twocaptcha href="{TWOCAPTCHA_LINK_PATH}" '
        f'rel="sponsored noopener noreferrer" target="_blank">{message(label)}</a>'
    )


def render_solving_alert():
    """The alert, or its hidden place for the script that brings the current balance."""
    alert = solving_alert()
    shown = alert or {
        "state": "warn",
        "key": "Top up 2Captcha",
        "values": None,
        "action": "Top up 2Captcha",
    }
    return f"""<div class="solving-alert {shown["state"]}" id="solving-alert" role="alert"{"" if alert else " hidden"}>
        {message(shown["key"], shown["values"], css="solving-alert-text")}
        {twocaptcha_link(shown["action"])}
    </div>
    <script defer src="/static/twocaptcha.js"></script>"""


def save_twocaptcha_key(config, value):
    """Save a key only after 2Captcha accepted it; the answer is an error text or empty."""
    if value == "***":
        return ""
    if not value:
        return "Enter a valid 2Captcha API key."
    state, balance = request_account(value)
    if state == "invalid":
        return "2Captcha rejected this API key. It was not saved."
    if state == "unknown":
        return "Quasarr could not check this API key with 2Captcha. It was not saved. Try again."
    config.save("twocaptcha", value)
    remember_account(value, state, balance)
    return ""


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
        key_error = ""
        if action == "twocaptcha":
            # Outside the lock: waiting for 2Captcha must not hold up the GitHub sign-in.
            if request.forms.get("clear"):
                config.delete(action)
            else:
                key_error = save_twocaptcha_key(
                    config, request.forms.getunicode("credential", "").strip()
                )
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

        access, access_key, access_values = github_status(config)
        state, status, status_values = solving_status(config)
        connected = access != "none"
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
        if connected:
            actions.append(
                f'<div class="row">{message("Access", css="row-label")}'
                f'<span class="row-value">{light(access)}'
                f"{message(access_key, access_values)}</span></div>"
            )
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
            f"{message(stored)} · {twocaptcha_link('Get a 2Captcha key')}",
            action="twocaptcha",
            note="twocaptcha-balance" if stored == "Saved" else "",
        )
        if key_error:
            provider = (
                '<p class="group-note" id="twocaptcha-error" role="alert" '
                f'data-state="error">{message(key_error)}</p>{provider}'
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
            <p class="page-status" id="solving-status">{light(state)}{message(status, status_values)}</p>
        </header>
        {render_solving_alert()}
        <p class="group-note" role="status" data-ui>{escape(notice)}</p>
        <p class="group-note" id="github-copy-status" role="status"></p>
        {form(actions, "GitHub", foot=message("Quasarr checks your GitHub sign-in for sponsor or contributor access to CAPTCHA solving."))}
    </div>
    {provider}
</div>
""")

    @app.get("/go/<code>")
    def referral_go(code):
        target = REFERRAL_LINKS.get(code)
        if not target:
            abort(404, "Unknown referral link")
        response.set_header("Cache-Control", "no-store")
        redirect(target)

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
        config = Config("SponsorsHelper")
        key = config.get("twocaptcha")
        refresh_account(key)
        state, status, values = solving_status(config)
        balance = None
        if key:
            account, amount = cached_account(key)
            line_state, line = BALANCE_LINES[account]
            balance = {
                "state": line_state,
                "key": line,
                "values": _balance_values(amount),
            }
        return {
            "available": True,
            "status": {"state": state, "key": status, "values": values},
            "alert": solving_alert(config),
            "balance": balance,
        }
