"""Document shell for setup and authenticated application pages."""

import json
from html import escape

import quasarr.providers.html_images as images
from quasarr.web import HEAD, header, icon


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


def render_layout(
    inner_content, footer_content, *, api_key, token, path, version, helper_active
):
    head = f"""
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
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
        "SponsorsHelper active" if helper_active else "SponsorsHelper inactive"
    )
    helper_class = "helper active" if helper_active else "helper"
    # Build footer content
    footer_list = [
        footer_content,
        f"Quasarr v{escape(version)}",
        f'<a href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#sponsorshelper" target="_blank" rel="noopener" title="{helper_status}" aria-label="{helper_status}" class="{helper_class}">{icon("heart")}</a>',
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
    return f'<!doctype html><html lang="en">{body}</html>'
