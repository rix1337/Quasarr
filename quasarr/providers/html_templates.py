# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import time
from html import escape

from bottle import request, response

from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.auth import (
    browser_action_token,
    is_auth_enabled,
    is_browser_authenticated,
)
from quasarr.providers.log import warn
from quasarr.providers.version import get_version
from quasarr.providers.web_server import asset_version
from quasarr.storage.config import Config
from quasarr.web.layout import render_layout


def render_centered_html(inner_content, footer_content=""):
    response.set_header("Cache-Control", "no-store")
    api_key = ""
    if not is_auth_enabled() or is_browser_authenticated():
        try:
            api_key = Config("API").get("key") or ""
        except Exception:
            api_key = ""

    # Expire stale automation status
    if shared_state.values.get("helper_active", False):
        last_seen = shared_state.values.get("helper_last_seen", 0)
        if time.time() - last_seen > 300:
            warn(
                translate(
                    "Automatic CAPTCHA solving has been inactive for five minutes."
                )
            )
            shared_state.update("helper_active", False)

    helper_active = shared_state.values.get("helper_active", False)
    if helper_active:
        from quasarr.api.config.sponsors import solving_blocked

        helper_active = not solving_blocked()

    return render_layout(
        inner_content,
        footer_content,
        api_key=api_key,
        token=browser_action_token(),
        path=None if request.environ.get("quasarr.setup") else request.path,
        version=get_version(),
        helper_active=helper_active,
        assets=asset_version(),
    )


def render_button(text, button_type="primary", attributes=None):
    cls = "btn-primary" if button_type == "primary" else "btn-secondary"
    attr_str = ""
    if attributes:
        attr_str = " ".join(
            f'{key}="{escape(str(value))}"' for key, value in attributes.items()
        )
    return f'<button class="{cls}" {attr_str}>{escape(text)}</button>'


def render_form(header, form="", assets="", footer_content=""):
    content = f"""
    <h2>{escape(header)}</h2>
    {form}
    {assets}
    """
    return render_centered_html(content, footer_content)


def render_success(message, timeout=10, optional_text=""):
    button = render_button(
        "Wait time... " + str(timeout),
        "secondary",
        {
            "id": "nextButton",
            "disabled": "true",
            "data-seconds": timeout,
        },
    )
    return render_form(message, f'{optional_text}<form action="/">{button}</form>')


def render_success_no_wait(message, optional_text=""):
    return render_form(message, f'{optional_text}<a href="/">Continue</a>')


def render_fail(message):
    return render_form(message, '<a href="/">Back</a>')
