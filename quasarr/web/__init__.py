"""Local browser assets shared by setup and the running application."""

HEAD = """
<link rel="stylesheet" href="/static/app.css">
<script src="/static/i18n.js"></script>
<script defer src="/static/app.js"></script>
"""

HEADER = """
<header class="app-bar">
  <a href="/" class="brand" translate="no"><img src="/static/images/logo.webp" alt="" width="34" height="34">Quasarr</a>
  <div class="language">
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/></svg>
    <select id="ui-language" aria-label="Interface language" translate="no">
      <option value="en" lang="en">English</option>
      <option value="de" lang="de">Deutsch</option>
      <option value="fr" lang="fr">Français</option>
      <option value="es" lang="es">Español</option>
    </select>
  </div>
</header>
"""

# All navigation and settings symbols use the same 24-unit stroke grid.
_ICONS = {
    "home": "M3 11 12 3l9 8v9H15v-6H9v6H3z",
    "packages": "M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10M8 4l9 5",
    "statistics": "M4 20V9M12 20V4M20 20v-7",
    "sites": "M3 12h18M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18M12 3c-6 4-6 14 0 18 6-4 6-14 0-18",
    "categories": "M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
    "api": "m7 7-5 5 5 5m10-10 5 5-5 5m-3-14-4 18",
    "jd": "M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
    "flaresolverr": "M7 18H6a4 4 0 0 1 0-8 6 6 0 0 1 12 0 4 4 0 0 1 0 8h-1M13 11l-3 5h4l-3 5",
    "arr": "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
    "crypter": "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v3",
    "notifications": "M5 17h14l-2-3V9a5 5 0 0 0-10 0v5zM10 20q2 2 4 0M12 2v2",
    "captcha": "M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6",
}


def icon(name):
    return f'<svg class="symbol" aria-hidden="true" viewBox="0 0 24 24"><path d="{_ICONS[name]}"/></svg>'


def header():
    from bottle import request

    if request.environ.get("quasarr.setup"):
        return HEADER
    path = request.path
    if path.startswith(("/sites/", "/sources/")):
        path = "/hostnames"
    nav = []
    for address, name, label in [
        ("/", "home", "Overview"),
        ("/packages", "packages", "Packages"),
        ("/captcha", "captcha", "CAPTCHAs"),
        ("/statistics", "statistics", "Statistics"),
        ("/hostnames", "sites", "Sites"),
        ("/categories", "categories", "Categories"),
    ]:
        active = ' aria-current="page"' if path == address else ""
        badge = (
            '<span id="captcha-badge" class="captcha-count" aria-live="polite" hidden></span>'
            if address == "/captcha"
            else ""
        )
        nav.append(
            f'<a href="{address}"{active}>{icon(name)}<span data-ui>{label}</span>{badge}</a>'
        )
    return HEADER.replace(
        '<div class="language">',
        '<nav class="primary-nav">' + "".join(nav) + '</nav><div class="language">',
    )
