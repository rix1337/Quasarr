# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
from html import escape

from bottle import redirect, request

import quasarr.providers.html_images as images
from quasarr.api.jdownloader import get_jdownloader_disconnected_page
from quasarr.downloads.packages import delete_package, get_packages
from quasarr.providers import shared_state
from quasarr.providers.auth import require_api_key, require_browser_action
from quasarr.providers.html_templates import render_button, render_centered_html
from quasarr.storage.categories import get_download_category_emoji
from quasarr.web.actions import confirm_delete


def _get_category_emoji(cat):
    if cat == "not_quasarr":
        return "❓"
    return get_download_category_emoji(cat)


def _format_size(mb=None, bytes_val=None):
    if bytes_val is not None:
        if bytes_val == 0:
            return "? MB"
        if bytes_val < 1024:
            return f"{bytes_val} B"
        if bytes_val < 1024 * 1024:
            return f"{bytes_val // 1024} KB"
        mb = bytes_val / (1024 * 1024)
    if mb is None or mb == 0:
        return "? MB"
    if mb < 1024:
        return f"{mb:.0f} MB"
    return f"{mb / 1024:.1f} GB"


def _package_actions(
    package_id,
    name,
    category,
    archive,
    status,
    size,
    storage,
    *,
    captcha=False,
    extraction="",
    eta="",
    percentage="",
):
    details = dict(
        id=str(package_id),
        name=name,
        category=category,
        isArchive="Yes" if archive else "No",
        status=status,
        size=size,
        storage=storage,
        isCaptcha=captcha,
        extractionStatus=extraction,
        eta=eta,
        percentage=str(percentage),
    )
    solve = (
        '<button class="btn-small primary-thin" data-action="solve">🔓 Solve CAPTCHA</button>'
        if captcha and package_id
        else ""
    )
    delete = (
        '<button class="btn-small danger" data-action="delete" aria-label="Delete">🗑️</button>'
        if package_id
        else ""
    )
    return f"""
        <div class="package-actions" data-package="{escape(json.dumps(details))}">
            <button class="btn-small info" data-action="info" aria-label="Package Details">ℹ️</button>
            {solve}
            <span class="spacer"></span>
            {delete}
        </div>
    """


def _render_queue_item(item):
    filename = item.get("filename", "Unknown")
    percentage = item.get("percentage", 0)
    if not isinstance(percentage, (int, float)):
        percentage = float(percentage)
    timeleft = item.get("timeleft", "??:??:??")
    bytes_val = item.get("bytes", 0)
    mb = item.get("mb", 0)
    cat = item.get("cat", "not_quasarr")
    is_archive = item.get("is_archive", False)
    nzo_id = item.get("nzo_id", "")
    storage = item.get("storage", "")

    is_captcha = "[CAPTCHA" in filename
    status_text = "Downloading"
    if is_captcha:
        status_emoji = "🔒"
        status_text = "Waiting for CAPTCHA Solution!"
    elif "[Extracting]" in filename:
        status_emoji = "📦"
        status_text = "Extracting"
    elif "[Paused]" in filename:
        status_emoji = "⏸️"
        status_text = "Paused"
    elif "[Linkgrabber]" in filename:
        status_emoji = "🔗"
        status_text = "Linkgrabber"
    else:
        status_emoji = "▶️"

    display_name = filename
    for prefix in [
        "[Downloading] ",
        "[Extracting] ",
        "[Paused] ",
        "[Linkgrabber] ",
        "[CAPTCHA not solved!] ",
    ]:
        display_name = display_name.replace(prefix, "")

    archive_badge = "📦" if is_archive else ""
    cat_emoji = _get_category_emoji(cat)
    size_str = _format_size(bytes_val=bytes_val) if bytes_val else _format_size(mb=mb)

    # Progress bar - show "waiting..." for 0%
    if percentage == 0:
        progress_html = '<span class="progress-waiting"></span>'
    else:
        progress_html = f'<div class="progress-track"><div class="progress-fill" style="width: {percentage}%"></div></div>'

    actions = _package_actions(
        nzo_id,
        display_name,
        cat,
        is_archive,
        status_text,
        size_str,
        storage,
        captcha=is_captcha,
        eta=timeleft,
        percentage=percentage,
    )

    cat_html = f'<span title="Category: {escape(str(cat))}">{cat_emoji}</span>'
    archive_html = (
        f'<span title="Archive: {escape(str(is_archive))}">{archive_badge}</span>'
        if is_archive
        else ""
    )

    return f"""
        <div class="package-card">
            <div class="package-header">
                <span class="status-emoji">{status_emoji}</span>
                <span class="package-name">{escape(str(display_name))}</span>
            </div>
            <div class="package-progress">
                {progress_html}
                <span class="progress-percent">{percentage}%</span>
            </div>
            <div class="package-details">
                <span>⏱️ {escape(str(timeleft))}</span>
                <span>💾 {size_str}</span>
                {cat_html}
                {archive_html}
            </div>
            {actions}
        </div>
    """


def _render_history_item(item):
    name = item.get("name", "Unknown")
    status = item.get("status", "Unknown")
    bytes_val = item.get("bytes", 0)
    category = item.get("category", "not_quasarr")
    is_archive = item.get("is_archive", False)
    extraction_status = item.get("extraction_status", "")
    fail_message = item.get("fail_message", "")
    nzo_id = item.get("nzo_id", "")
    storage = item.get("storage", "")

    is_error = status.lower() in ["failed", "error"] or fail_message
    card_class = "package-card error" if is_error else "package-card"

    cat_emoji = _get_category_emoji(category)
    size_str = _format_size(bytes_val=bytes_val)

    archive_emoji = ""
    if is_archive:
        if extraction_status == "SUCCESSFUL":
            archive_emoji = "✅"
        elif extraction_status == "RUNNING":
            archive_emoji = "⏳"
        else:
            archive_emoji = "📦"

    status_emoji = "❌" if is_error else "✅"
    error_html = (
        f'<div class="package-error">⚠️ {escape(str(fail_message))}</div>'
        if fail_message
        else ""
    )

    actions = _package_actions(
        nzo_id,
        name,
        category,
        is_archive,
        status,
        size_str,
        storage,
        extraction=extraction_status,
    )

    cat_html = f'<span title="Category: {escape(str(category))}">{cat_emoji}</span>'
    archive_html = (
        f'<span title="Archive Status: {escape(str(extraction_status))}">{archive_emoji}</span>'
        if is_archive
        else ""
    )

    return f'''
        <div class="{card_class}">
            <div class="package-header">
                <span class="status-emoji">{status_emoji}</span>
                <span class="package-name">{escape(str(name))}</span>
            </div>
            <div class="package-details">
                <span>💾 {size_str}</span>
                {cat_html}
                {archive_html}
            </div>
            {error_html}
            {actions}
        </div>
    '''


def _render_packages_content():
    """Render just the packages content (used for both full page and AJAX refresh)."""
    downloads = get_packages(shared_state)
    queue = downloads.get("queue", [])
    history = downloads.get("history", [])

    # Separate Quasarr packages from others
    quasarr_queue = [p for p in queue if p.get("cat") != "not_quasarr"]
    other_queue = [p for p in queue if p.get("cat") == "not_quasarr"]
    quasarr_history = [p for p in history if p.get("category") != "not_quasarr"]
    other_history = [p for p in history if p.get("category") == "not_quasarr"]

    # Check if there's anything at all
    has_quasarr_content = quasarr_queue or quasarr_history
    has_other_content = other_queue or other_history
    has_any_content = has_quasarr_content or has_other_content

    # Build queue section (only if has items)
    queue_html = ""
    if quasarr_queue:
        queue_items = "".join(_render_queue_item(item) for item in quasarr_queue)
        queue_html = f"""
            <div class="section">
                <h3>Downloading <span class="count">{len(quasarr_queue)}</span></h3>
                <div class="packages-list">{queue_items}</div>
            </div>
        """

    # Build history section (only if has items)
    history_html = ""
    if quasarr_history:
        history_items = "".join(
            _render_history_item(item) for item in quasarr_history[:10]
        )
        history_html = f"""
            <div class="section">
                <h3>Recent History <span class="count">{min(len(quasarr_history), 10)}</span></h3>
                <div class="packages-list">{history_items}</div>
            </div>
        """

    # Build "other packages" section (non-Quasarr)
    other_html = ""
    other_count = len(other_queue) + len(other_history)
    if other_count > 0:
        other_items = ""
        if other_queue:
            other_items += f"<h4>Queue ({len(other_queue)})</h4>"
            other_items += "".join(_render_queue_item(item) for item in other_queue)
        if other_history:
            other_items += f"<h4>History ({len(other_history)})</h4>"
            other_items += "".join(
                _render_history_item(item) for item in other_history[:5]
            )

        plural = "s" if other_count != 1 else ""
        # Only add separator class if there's Quasarr content above
        section_class = (
            "other-packages-section"
            if has_quasarr_content
            else "other-packages-section no-separator"
        )
        other_html = f'''
            <div class="{section_class}">
                <details id="otherPackagesDetails">
                    <summary id="otherPackagesSummary">Show {other_count} other package{plural}</summary>
                    <div class="other-packages-content">{other_items}</div>
                </details>
            </div>
        '''

    # Only show "no downloads" if there's literally nothing
    empty_html = ""
    if not has_any_content:
        empty_html = '<p class="empty-message">No packages</p>'

    return f"""
        <div class="packages-container">
            {queue_html}
            {history_html}
            {other_html}
            {empty_html}
        </div>
    """


def setup_packages_routes(app):
    app.get("/packages/delete/<package_id>", callback=confirm_delete)

    @app.post("/packages/delete/<package_id>")
    @require_browser_action
    def delete_package_route(package_id):

        # Get optional title parameter
        package_title = request.forms.getunicode("title") or None

        success = delete_package(shared_state, package_id, package_title)

        # Redirect back to packages page with status message via query param
        if success:
            redirect("/packages?deleted=1")
        else:
            redirect("/packages?deleted=0")

    @app.get("/api/packages/content")
    @require_api_key
    def packages_content_api():
        """AJAX endpoint - returns just the packages content HTML for background refresh."""
        try:
            device = shared_state.values["device"]
        except KeyError:
            device = None

        if not device:
            return """
                <div class="status-bar">
                    <span class="status-pill error">
                        ❌ JDownloader disconnected
                    </span>
                </div>
            """

        return _render_packages_content()

    @app.get("/api/packages/status")
    @require_api_key
    def packages_status_api():
        try:
            device = shared_state.values["device"]
        except KeyError:
            device = None

        if not device:
            return {
                "connected": False,
                "linkgrabber": {"is_collecting": False, "is_stopped": True},
                "queue_count": 0,
                "history_count": 0,
            }

        downloads = get_packages(shared_state)
        return {
            "connected": True,
            "linkgrabber": downloads.get(
                "linkgrabber", {"is_collecting": False, "is_stopped": True}
            ),
            "queue_count": len(downloads.get("queue", [])),
            "history_count": len(downloads.get("history", [])),
        }

    @app.get("/packages")
    def packages_status():
        try:
            device = shared_state.values["device"]
        except KeyError:
            device = None

        if not device:
            return get_jdownloader_disconnected_page(shared_state)

        # Check for delete status from redirect
        deleted = request.query.get("deleted")
        status_message = ""
        if deleted == "1":
            status_message = '<div class="status-message success">✅ Package deleted successfully.</div>'
        elif deleted == "0":
            status_message = (
                '<div class="status-message error">❌ Failed to delete package.</div>'
            )

        # Get rendered packages content using shared helper
        packages_content = _render_packages_content()

        back_btn = render_button("Back", "secondary", {"onclick": "location.href='/'"})

        packages_html = f'''
            <h1><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>
            <div class="section-tools"><h2>Packages</h2>
                <input type="search" id="package-filter" aria-label="Filter packages" placeholder="Filter packages">
            </div>
            <p id="no-packages-found" hidden>No matching packages</p>

            {status_message}

            <div id="slow-warning" class="slow-warning" style="display:none;">⚠️ Slow connection detected</div>

            <div id="packages-content">
                {packages_content}
            </div>

            <p>{back_btn}</p>

            <link rel="stylesheet" href="/static/packages.css">


        <script src="/static/packages.js"></script>
        '''

        return render_centered_html(packages_html)
