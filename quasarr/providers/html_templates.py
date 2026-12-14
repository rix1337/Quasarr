# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import time

import quasarr.providers.html_images as images
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.auth import (
    browser_action_token,
    is_auth_enabled,
    is_browser_authenticated,
)
from quasarr.providers.log import warn
from quasarr.providers.version import get_version
from quasarr.storage.config import Config
from quasarr.web import HEAD, header


def render_centered_html(inner_content, footer_content=""):
    api_key = ""
    if not is_auth_enabled() or is_browser_authenticated():
        try:
            api_key = Config("API").get("key") or ""
        except Exception:
            api_key = ""

    head = f"""
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>Quasarr</title>
        <link rel="icon" href="{images.favicon}" type="image/webp">
        <link rel="stylesheet" href="/static/base.css">
        {HEAD}
        <meta name="browser-action" content="{browser_action_token()}">
        <script type="application/json" id="browser-key">{json_for_script(api_key)}</script>
        <script src="/static/browser.js"></script>
    </head>"""

    # Determine SponsorsHelper status
    if shared_state.values.get("helper_active", False):
        last_seen = shared_state.values.get("helper_last_seen", 0)
        if time.time() - last_seen > 300:
            warn(
                translate(
                    "SponsorsHelper last seen more than 5 minutes ago. Deactivating..."
                )
            )
            shared_state.update("helper_active", False)

    if shared_state.values.get("helper_active", False):
        sponsors_helper_status = "SponsorsHelper active"
        sponsors_helper_emoji = "💖"
    else:
        sponsors_helper_status = "SponsorsHelper inactive"
        sponsors_helper_emoji = "💔"

    # Build footer content
    footer_list = [
        footer_content,
        f"Quasarr v{get_version()}",
        f'<a href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#sponsorshelper" target="_blank" title="{sponsors_helper_status}">{sponsors_helper_emoji}</a>',
    ]
    footer_html = " · ".join(filter(None, footer_list))

    body = f"""
    {head}
    <body>
        {header()}
        <main class="outer">
            <div class="inner">
                {inner_content}
            </div>
        </main>
        <footer>
            {footer_html}
        </footer>
    </body>
    """
    return f'<!doctype html><html lang="en">{body}</html>'


def render_button(text, button_type="primary", attributes=None):
    cls = "btn-primary" if button_type == "primary" else "btn-secondary"
    attr_str = ""
    if attributes:
        attr_str = " ".join(f'{key}="{value}"' for key, value in attributes.items())
    return f'<button class="{cls}" {attr_str}>{text}</button>'


def render_form(header, form="", script="", footer_content=""):
    content = f'''
    <h1 onclick="window.location.href='/'"><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
    <h2>{header}</h2>
    {form}
    {script}
    '''
    return render_centered_html(content, footer_content)


def render_success(message, timeout=10, optional_text=""):
    button_html = render_button(
        f"Wait time... {timeout}", "secondary", {"id": "nextButton", "disabled": "true"}
    )
    script = f"""
        <script>
            let counter = {timeout};
            const btn = document.getElementById('nextButton');
            const interval = setInterval(() => {{
                counter--;
                btn.innerText = `Wait time... ${{counter}}`;
                if (counter === 0) {{
                    clearInterval(interval);
                    btn.innerText = 'Continue';
                    btn.disabled = false;
                    btn.className = 'btn-primary';
                    btn.onclick = () => window.location.href = '/';
                }}
            }}, 1000);
        </script>
    """
    content = f'''<h1 onclick="window.location.href='/'"><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
    <h2>{message}</h2>
    {optional_text}
    {button_html}
    {script}
    '''
    return render_centered_html(content)


def render_success_no_wait(message, optional_text=""):
    button_html = render_button(
        "Continue", "primary", {"onclick": "window.location.href='/'"}
    )
    content = f'''<h1 onclick="window.location.href='/'"><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
    <h2>{message}</h2>
    {optional_text}
    {button_html}
    '''
    return render_centered_html(content)


def render_fail(message):
    button_html = render_button(
        "Back", "secondary", {"onclick": "window.location.href='/'"}
    )
    return render_centered_html(f"""<h1 onclick="window.location.href='/'"><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
        <h2>{message}</h2>
        {button_html}
    """)


def json_for_script(value):
    """JSON that cannot close or break out of the script element holding it."""
    return (
        json.dumps(value)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )
