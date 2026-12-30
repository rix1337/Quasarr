from html import escape

import quasarr.providers.html_images as images
from quasarr.web import HEAD, header
from quasarr.web.layout import versioned_static


def render_login(next_url, error, version, *, generated_password=False, assets=None):
    error_html = f'<p role="alert"><b>{escape(str(error))}</b></p>' if error else ""
    password_hint = (
        "<p data-ui>Check the first startup log or the password file in your Docker volume.</p>"
        "<p><code>/config/admin-password</code></p>"
        if generated_password
        else ""
    )
    page = f'''<!doctype html><html lang="en">
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
        <title>Quasarr - Login</title>
        <link rel="icon" href="{images.favicon}" type="image/webp">
        <link rel="stylesheet" href="/static/base.css">
    {HEAD}
    </head>
    <body class="login">
        {header()}
        <div class="outer">
            <div class="inner">
                <h1><img src="{images.logo}" class="logo" alt="Quasarr"/>Quasarr</h1>
                <h2>Sign in</h2>
                {error_html}
                {password_hint}
                <form method="post" action="/login">
                    <input type="hidden" name="next" value="{escape(next_url)}">
                    <label for="username">Username</label>
                    <input type="text" id="username" name="username" autocomplete="username" required>
                    <label for="password">Password</label>
                    <input type="password" id="password" name="password" autocomplete="current-password" required>
                    <button type="submit" class="btn-primary">Login</button>
                </form>
            </div>
        </div>
        <footer>Quasarr v{escape(version)}</footer>
    </body>
    </html>'''
    return versioned_static(page, assets or version)
