"""Local browser assets shared by setup and the running application."""

from quasarr.i18n import LANGUAGES

HEAD = f"""
<link rel="stylesheet" href="/static/app.css">
<link rel="stylesheet" href="/static/groups.css">
<script src="/static/i18n.js" data-languages="en {" ".join(LANGUAGES)}"></script>
<script src="/static/groups.js"></script>
<script defer src="/static/app.js"></script>
"""


def _app_bar(navigation=""):
    return f"""
<header class="app-bar">
  <a href="/" class="brand" translate="no"><img src="/static/images/logo.webp" alt="" width="34" height="34">Quasarr</a>
  {navigation}
  <div class="language">
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/></svg>
    <select id="ui-language" aria-label="Interface language" translate="no">
      <option value="en" lang="en">English</option>
      <option value="de" lang="de">Deutsch</option>
      <option value="fr" lang="fr">Français</option>
      <option value="es" lang="es">Español</option>
      <option value="it" lang="it">Italiano</option>
      <option value="pt" lang="pt-BR">Português</option>
      <option value="ru" lang="ru">Русский</option>
      <option value="uk" lang="uk">Українська</option>
      <option value="zh" lang="zh-Hans">简体中文</option>
    </select>
  </div>
</header>
"""


# All navigation and settings symbols use the same 24-unit stroke grid.
_ICONS = {
    "check": "m5 12 4 4 10-10",
    "clock": "M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18M12 7v5l3 2",
    "heart": "M12 20 4 12C-2 5 7 0 12 6c5-6 14-1 8 6Z",
    "plus": "M5 12h14M12 5v14",
    "menu": "M3 5h18M3 12h18M3 19h18",
    "close": "m5 5 14 14M19 5 5 19",
    "alert": "M12 3 2 21h20L12 3Zm0 6v5m0 3v.1",
    "external": "M14 4h6v6m0-6L9 15m1-10H4v15h15v-6",
    "trash": "M4 6h16M9 6V3h6v3m-9 0 1 15h10l1-15m-8 4v7m4-7v7",
    "info": "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M12 11v5m0-9v.5",
    "next": "m9 6 6 6-6 6",
    "home": "M3 11 12 3l9 8v9H15v-6H9v6H3z",
    "packages": "M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10M8 4l9 5",
    "statistics": "M4 20V9M12 20V4M20 20v-7",
    "sites": "M3 12h18M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18M12 3c-6 4-6 14 0 18 6-4 6-14 0-18",
    "categories": "M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
    "api": "m7 7-5 5 5 5m10-10 5 5-5 5m-3-14-4 18",
    "key": "M15 3a6 6 0 0 0-5 9l-7 7v2h4l2-2v-2h2l2-2a6 6 0 1 0 2-12Zm2 5h.01",
    "jd": "M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
    "browser_solver": "M7 18H6a4 4 0 0 1 0-8 6 6 0 0 1 12 0 4 4 0 0 1 0 8h-1M13 11l-3 5h4l-3 5",
    "arr": "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
    "crypter": "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v3",
    "notifications": "M5 17h14l-2-3V9a5 5 0 0 0-10 0v5zM10 20q2 2 4 0M12 2v2",
    "warning": "M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3zM12 9v5m0 3v.1",
    "captcha": "M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6",
    "settings": "M4 7h9m4 0h3M4 17h3m4 0h9M15 4v6M9 14v6",
}


def icon(name):
    return f'<svg class="symbol" aria-hidden="true" viewBox="0 0 24 24"><path d="{_ICONS[name]}"/></svg>'


def header(path=None):
    if path is None:
        return _app_bar()
    if path.startswith(("/sites/", "/sources/")):
        path = "/sites"
    if path.startswith("/captcha/"):
        path = "/captcha"
    if path.startswith("/settings/"):
        path = "/settings"
    nav = []
    for address, name, label in [
        ("/", "home", "Overview"),
        ("/packages", "packages", "Packages"),
        ("/captcha", "captcha", "CAPTCHAs"),
        ("/statistics", "statistics", "Statistics"),
        ("/sites", "sites", "Sites"),
        ("/categories", "categories", "Categories"),
        ("/settings", "settings", "Settings"),
        ("/help", "info", "Help"),
    ]:
        active = ' aria-current="page"' if path == address else ""
        badge = ""
        if name in ("captcha", "sites"):
            badge = f'<span id="{name}-badge" class="nav-count" aria-live="polite" hidden></span>'
        nav.append(
            f'<a href="{address}"{active}>{icon(name)}<span data-ui>{label}</span>{badge}</a>'
        )
    return _app_bar(f"""
        <a href="/sites" class="nav-shortcut sites-shortcut" title="Sites needing attention" hidden>
            {icon("warning")}<span class="sr-only" data-ui>Sites needing attention</span>
            <span class="nav-count" aria-live="polite"></span>
        </a>
        <a href="/captcha" class="nav-shortcut captcha-shortcut" title="CAPTCHAs" hidden>
            {icon("captcha")}<span class="sr-only" data-ui>CAPTCHAs</span>
            <span class="nav-count" aria-live="polite"></span>
        </a>
        <button type="button" class="menu-toggle" aria-label="Menu" aria-expanded="false" aria-controls="primary-nav ui-language">
            {icon("menu")}{icon("close")}
        </button>
        <nav class="primary-nav" id="primary-nav">{"".join(nav)}</nav>
    """)
