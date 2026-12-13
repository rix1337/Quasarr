# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from bottle import response

import quasarr.providers.html_images as images
from quasarr.providers.auth import add_auth_hook, add_auth_routes
from quasarr.providers.html_templates import (
    render_button,
    render_centered_html,
)


def render_reconnect_success(message):
    """Continue as soon as the next setup step is ready."""
    button_html = render_button(
        "Continue", "primary", {"id": "reconnectBtn", "onclick": "location.href='/'"}
    )
    script = """
        <script>
        async function nextStep() {
            try {
                const response = await fetch('/', {method: 'HEAD', cache: 'no-store'});
                if (response.ok) { location.replace('/'); return; }
            } catch {}
            setTimeout(nextStep, 750);
        }
        setTimeout(nextStep, 650);
        </script>
    """

    content = f'''<h1><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
    <h2>✅ Success</h2>
    <p>{message}</p>
    {button_html}
    {script}
    '''
    return render_centered_html(content)


def add_no_cache_headers(app):
    """Add hooks to prevent browser caching of setup pages."""

    @app.hook("after_request")
    def set_no_cache():
        response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
        response.set_header("Pragma", "no-cache")
        response.set_header("Expires", "0")


def setup_auth(app):
    """Add authentication to setup app if enabled."""
    add_auth_routes(app)
    add_auth_hook(app)


__all__ = [
    "add_no_cache_headers",
    "render_reconnect_success",
    "setup_auth",
]
