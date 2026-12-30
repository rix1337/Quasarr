"""Document shell for setup and authenticated application pages."""

import json
import re
from html import escape
from urllib.parse import quote

import quasarr.providers.html_images as images
from quasarr.web import HEAD, header, icon

RELEASES_URL = "https://github.com/rix1337/Quasarr/releases/tag/"
SPONSORS_URL = "https://github.com/sponsors/rix1337"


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


_STATIC_REF = re.compile(r"""((?:src|href)=["'])(/static/[^"'?#]+)(["'])""")


def versioned_static(html, version):
    """Tie local asset URLs to a tag so browsers fetch new files after an update."""
    tag = quote(str(version), safe="")
    return _STATIC_REF.sub(lambda m: f"{m[1]}{m[2]}?v={tag}{m[3]}", html)


def render_layout(
    inner_content,
    footer_content,
    *,
    api_key,
    token,
    path,
    version,
    helper_active,
    assets=None,
):
    head = f"""
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
        <title>Quasarr</title>
        <link rel="icon" href="{images.favicon}" type="image/webp">
        <link rel="stylesheet" href="/static/base.css">
        {HEAD}
        <meta name="browser-action" content="{escape(token)}">
        <script type="application/json" id="browser-key">{json_for_script(api_key)}</script>
        <script src="/static/browser.js"></script>
        <script defer src="/static/setup.js"></script>
    </head>"""

    helper_status = (
        "Automatic CAPTCHA solving active"
        if helper_active
        else "Automatic CAPTCHA solving inactive"
    )
    helper_class = "helper active" if helper_active else "helper"
    # Build footer content
    footer_list = [
        footer_content,
        f'<a href="{RELEASES_URL}v.{quote(version, safe=".")}" target="_blank" rel="noopener" translate="no">Quasarr v{escape(version)}</a>',
        f'<a href="{SPONSORS_URL}" target="_blank" rel="noopener" title="{helper_status}" aria-label="{helper_status}" class="{helper_class}">{icon("heart")}</a>',
    ]
    footer_html = " · ".join(filter(None, footer_list))

    body = f"""
    {head}
    <body>
        {header(path)}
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
    return versioned_static(
        f'<!doctype html><html lang="en">{body}</html>', assets or version
    )
