"""Collect the URL integrations use to reach a new Docker installation."""

from html import escape
from urllib.parse import urlsplit

from bottle import Bottle, request

from quasarr.providers import web_server
from quasarr.providers.auth import browser_action_token, require_browser_action
from quasarr.providers.html_templates import render_form
from quasarr.storage.setup.common import add_no_cache_headers, setup_auth
from quasarr.web.setup import render_reconnect_success


def normalize_advertised_address(value):
    value = value.strip()
    if any(char.isspace() or char == "\\" for char in value):
        raise ValueError("Invalid address")
    parts = urlsplit(value)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ValueError("Invalid address")
    port = parts.port
    if port == 0:
        raise ValueError("Invalid port")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}:{port}"


def configure_advertised_address(settings):
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    def form(address, error=""):
        return render_form(
            "Quasarr address",
            f"""
            <p data-ui>Enter the URL your integrations can use to reach Quasarr.</p>
            <p role="status" data-ui>{escape(error)}</p>
            <form method="post" data-setup>
                <input type="hidden" name="csrf" value="{browser_action_token()}">
                <label for="advertised-address">Address</label>
                <input id="advertised-address" name="address" type="url" required value="{escape(address)}">
                <button type="submit">Save</button>
            </form>
            """,
        )

    @app.get("/")
    def show():
        return form("")

    @app.post("/")
    @require_browser_action
    def save():
        value = request.forms.get("address", "")
        try:
            address = normalize_advertised_address(value)
        except ValueError:
            return form(
                value, "Enter an HTTP or HTTPS address with a host and optional port."
            )
        settings.save("internal_address", address)
        web_server.finish_setup_step()
        return render_reconnect_success("Quasarr address saved.")

    web_server.serve_setup(app)
    return settings.get("internal_address")
