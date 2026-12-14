# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from html import escape

import quasarr.providers.html_images as images
from quasarr.providers.html_templates import render_centered_html
from quasarr.web.layout import json_for_script


def _chart(chart_id, label, empty, days, series, meta, details=None):
    data = {
        "id": chart_id,
        "meta": meta,
        "history": {
            "days": days,
            "series": {key: series[key] for key, _, _ in meta},
            "details": details or {},
        },
    }
    return f"""
<div class="hist-card">
    <script type="application/json">{json_for_script(data)}</script>
    <div class="hist-legend" id="{chart_id}-legend"></div>
    <div class="hist-wrap" id="{chart_id}-wrap">
        <svg class="hist-svg" id="{chart_id}-svg" viewBox="0 0 800 260" role="img" aria-label="{escape(label)}"></svg>
        <div class="hist-tip" id="{chart_id}-tip" hidden></div>
    </div>
    <div class="stat-subtitle" id="{chart_id}-empty" hidden>{escape(empty)}</div>
</div>
"""


def render_history_charts(history):
    downloads = _chart(
        "dl",
        "Daily downloads, last 30 days",
        "No downloads recorded yet.",
        history["days"],
        history["series"],
        [
            ["packages", "Packages downloaded", "#22c55e"],
            ["failed", "Failed downloads", "#ef4444"],
        ],
    )
    captchas = _chart(
        "cap",
        "Daily CAPTCHA decryptions, last 30 days",
        "No CAPTCHA decryptions recorded yet.",
        history["days"],
        history["series"],
        [
            ["auto", "Automatic", "#3b82f6"],
            ["manual", "Manual", "#f59e0b"],
            ["decrypt_failed", "Failed decryptions", "#ef4444"],
        ],
    )
    issues = _chart(
        "iss",
        "Daily site availability, last 30 days",
        "No site data recorded yet.",
        history["days"],
        {
            "hosts": history["hosts"],
            "issues": history["issues"],
            "timeouts": history["timeouts"],
        },
        [
            ["hosts", "Sites added", "#22c55e"],
            ["issues", "Sites with errors", "#ef4444"],
            ["timeouts", "Sites unreachable", "#f59e0b"],
        ],
        {"issues": history["issue_hosts"], "timeouts": history["timeout_hosts"]},
    )
    return f"""
    <link rel="stylesheet" href="/static/history.css">
    <h3>📦 Downloads</h3>{downloads}
    <h3>🧩 CAPTCHAs</h3>{captchas}
    <h3>🌐 Sites</h3>{issues}
    <script src="/static/history.js"></script>
    """


def render_statistics(history, has_errors):
    report_button = ""
    if has_errors:
        report_button = '<a href="/statistics/report-site-errors" target="_blank" rel="noopener">Report site errors</a>'

    stats_html = f"""
    <h1><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
    <h2>Statistics</h2>
    <div class="stats-container">
        {render_history_charts(history)}
    </div>

    <p>
        <a href="/">Back</a>
        {report_button}
    </p>


    """

    return render_centered_html(stats_html)


def no_site_errors(version):
    return render_centered_html(
        f"""
    <h1><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
    <p>No site errors logged by v{escape(version)}.</p>
    <p><a href="/statistics">Back</a></p>
    """
    )
