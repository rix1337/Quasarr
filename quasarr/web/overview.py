# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from datetime import datetime, timezone
from html import escape

from quasarr.downloads.backends.config import BACKENDS
from quasarr.providers.html_templates import render_centered_html
from quasarr.web.layout import json_for_script
from quasarr.web.settings import LEGACY_ANCHORS, group, light, message, settings_status


def _tile(slug, name, state, status, href=None, extra="", attributes=""):
    """One status tile; a link when it leads to the page that explains it."""
    tag, link = ("a", f' href="{href}"') if href else ("div", "")
    return f"""
        <{tag} class="tile" id="tile-{slug}"{link}{attributes}>
            <span class="tile-head">{light(state)}<strong class="tile-title">{escape(name)}</strong></span>
            {status}{extra}
        </{tag}>"""


def _sites_status(working, total, broken, needs=0):
    """Red only when a site is broken; a site that needs you, or none added yet, is amber."""
    if not total:
        return "warn", ("No sites added", None)
    state = "error" if broken else "warn" if needs or working != total else "ok"
    if not needs:
        return state, ("{working} working", {"working": working})
    if not working:
        return state, (
            ("1 needs you", None)
            if needs == 1
            else ("{count} need you", {"count": needs})
        )
    if needs == 1:
        return state, ("{working} working · 1 needs you", {"working": working})
    return state, (
        "{working} working · {count} need you",
        {"working": working, "count": needs},
    )


def render_overview(*, ctx, pending, logout):
    from quasarr.api.config.sponsors import render_solving_alert

    status = settings_status(ctx)
    working, total = ctx["working_count"], ctx["total_count"]
    needs = ctx["issue_count"]
    sites_state, (sites_key, sites_values) = _sites_status(
        working, total, ctx.get("broken_count", 0), needs
    )

    def line(key, values=None, css="tile-status"):
        return message(key, values, css=css)

    def service(slug, name, href=None):
        entry = status[slug]
        return _tile(
            slug,
            name,
            entry["state"],
            line(entry["key"], entry["values"]),
            href or f"/settings/{slug}",
        )

    uptime = ""
    started = ctx.get("started_at")
    if started:
        moment = datetime.fromtimestamp(started, timezone.utc)
        uptime = (
            '<span class="tile-detail" id="quasarr-uptime" data-started="'
            f'{moment.isoformat()}">{moment:%Y-%m-%d %H:%M} UTC</span>'
        )
    update = ctx.get("update_version")
    if update:
        quasarr_state = "warn"
        quasarr_status = line("Update available: {version}", {"version": update})
        extra = (
            '<a class="tile-detail" target="_blank" rel="noopener noreferrer"'
            ' href="https://github.com/rix1337/Quasarr/releases/latest" data-ui>Release notes</a>'
        )
    else:
        quasarr_state = "ok"
        quasarr_status = line("Up to date")
        extra = ""
    quasarr_status = (
        f'<span class="tile-version" translate="no">v{escape(ctx["version"])}</span>'
        + quasarr_status
    )

    captcha_key = "{count} waiting" if pending else "Nothing waiting"
    sponsor = [service("github", "CAPTCHA solving")] if "github" in status else []
    selected = ctx.get("downloader_status", {}).get("selected")
    tiles = [
        _tile(
            "quasarr",
            "Quasarr",
            quasarr_state,
            quasarr_status,
            extra=extra + uptime,
        ),
        service("downloader", BACKENDS.get(selected, "Downloader")),
        *sponsor,
        _tile(
            "sites",
            "Sites",
            sites_state,
            line(sites_key, sites_values),
            "/sites",
            attributes=' data-tile="sites"',
        ),
        _tile(
            "captchas",
            "CAPTCHAs",
            "warn" if pending else "ok",
            line(captcha_key, {"count": pending}, "tile-status captcha-status"),
            "/captcha",
        ),
        _tile(
            "packages",
            "Packages",
            "none",
            line("Checking…", css="tile-status packages-status"),
            "/packages",
        ),
        service("radarr", "Radarr"),
        service("sonarr", "Sonarr"),
    ]
    config = {
        "issue_count": needs,
        "anchors": LEGACY_ANCHORS,
    }
    link_group = group(
        [
            '<a class="row" id="row-statistics" href="/statistics">'
            '<span class="row-label" data-ui>Statistics</span>'
            '<span class="row-go" aria-hidden="true">›</span></a>',
            '<a class="row" id="row-categories" href="/categories">'
            '<span class="row-label" data-ui>Categories</span>'
            '<span class="row-go" aria-hidden="true">›</span></a>',
            '<a class="row" id="row-settings" href="/settings">'
            '<span class="row-label" data-ui>Settings</span>'
            '<span class="row-go" aria-hidden="true">›</span></a>',
            '<a class="row" id="help-row" href="/help">'
            '<span class="row-label" data-ui>Help</span>'
            '<span class="row-go" aria-hidden="true">›</span></a>',
        ],
        css="help-group",
    )
    info = f"""
    <h2 class="overview" data-ui>Overview</h2>
    <div class="dash">{render_solving_alert()}<div class="tiles" id="tiles">{"".join(tiles)}
    </div>
    {link_group}
    </div>

    <link rel="stylesheet" href="/static/dashboard.css">
    <script type="application/json" id="settings-config">{json_for_script(config)}</script>
    <script src="/static/overview.js"></script>
    """
    logout_html = '<a href="/logout">Logout</a>' if logout else ""
    return render_centered_html(info, footer_content=logout_html)
