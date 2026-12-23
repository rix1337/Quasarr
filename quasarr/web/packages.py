# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
from html import escape
from urllib.parse import quote

from quasarr.constants import DOWNLOAD_CATEGORIES
from quasarr.downloads.backends.config import BACKENDS
from quasarr.providers.html_templates import render_centered_html
from quasarr.web import icon


def get_download_category_emoji(name):
    """Returns the emoji for a category."""
    # Emojis are static constants and intentionally not persisted in DB.
    return DOWNLOAD_CATEGORIES.get(name, {}).get("emoji", "📁")


def _get_category_emoji(cat):
    if cat == "not_quasarr":
        return "❓"
    return get_download_category_emoji(cat)


def _category_label(category):
    return "Not a Quasarr package" if category == "not_quasarr" else str(category)


def _extraction_label(status):
    return {
        "SUCCESSFUL": "Extracted",
        "RUNNING": "Extracting",
        "FAILED": "Extraction failed",
    }.get(status, "Archive")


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
    in_pyload=False,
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
        inPyload=in_pyload,
        extractionStatus=_extraction_label(extraction) if extraction else "",
        eta=eta,
        percentage=str(percentage),
    )
    solve = (
        f'<a class="package-solve" href="/captcha?package_id={quote(str(package_id), safe="")}">{icon("captcha")}<span data-ui>Solve CAPTCHA</span></a>'
        if captcha and package_id
        else ""
    )
    delete = (
        f'<button class="package-tool" type="button" data-action="delete" aria-label="Delete">{icon("trash")}</button>'
        if package_id
        else ""
    )
    return f"""
        <div class="package-actions" data-package="{escape(json.dumps(details))}">
            {solve}
            <button class="package-tool" type="button" data-action="info" aria-label="Package Details">{icon("info")}</button>
            {delete}
        </div>
    """


def _render_queue_item(item, pyload_ids=()):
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

    # The SAB filename carries the display phase, including translated
    # wait states. Only consume a leading phase, never tags in the title.
    phase, separator, title = filename.partition("] ")
    labelled = bool(separator and phase.startswith("["))
    is_captcha = item.get("type") == "protected" or phase == "[CAPTCHA not solved!"
    status_text = (
        "CAPTCHA required" if is_captcha else phase[1:] if labelled else "Downloading"
    )
    display_name = title if labelled else filename

    archive_badge = icon("packages") if is_archive else ""
    cat_emoji = _get_category_emoji(cat)
    size_str = _format_size(bytes_val=bytes_val) if bytes_val else _format_size(mb=mb)

    progress_html = ""
    if not is_captcha:
        progress_html = f"""
            <div class="package-progress">
                <progress class="progress-track" value="{percentage}" max="100" aria-label="Download progress"></progress>
                <span class="progress-percent">{percentage}%</span>
            </div>"""
    eta = "" if is_captcha or timeleft in ("??:??:??", "23:59:59") else timeleft
    eta_html = f"<span>{escape(str(eta))}</span>" if eta else ""

    actions = _package_actions(
        nzo_id,
        display_name,
        cat,
        is_archive,
        status_text,
        size_str,
        storage,
        captcha=is_captcha,
        eta=eta,
        percentage="" if is_captcha else percentage,
        in_pyload=nzo_id in pyload_ids,
    )

    cat_html = f'<span title="{escape(_category_label(cat))}">{cat_emoji}</span>'
    archive_html = f'<span title="Archive">{archive_badge}</span>' if is_archive else ""

    return f"""
        <div class="package-card">
            <div class="package-header">
                <span class="status-line {"warning" if is_captcha else ""}">{escape(status_text)}</span>
                <span class="package-name">{escape(str(display_name))}</span>
            </div>
            {progress_html}
            <div class="package-details">
                {eta_html}
                <span>{size_str}</span>
                {cat_html}
                {archive_html}
            </div>
            {actions}
        </div>
    """


def _render_history_item(item, pyload_ids=()):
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

    archive_icon = ""
    if is_archive:
        if extraction_status == "SUCCESSFUL":
            archive_icon = icon("check")
        elif extraction_status == "RUNNING":
            archive_icon = icon("clock")
        else:
            archive_icon = icon("packages")

    error_html = (
        f'<div class="package-error" data-ui>{escape(str(fail_message))}</div>'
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
        in_pyload=nzo_id in pyload_ids,
    )

    cat_html = f'<span title="{escape(_category_label(category))}">{cat_emoji}</span>'
    archive_html = (
        f'<span title="{_extraction_label(extraction_status)}">{archive_icon}</span>'
        if is_archive
        else ""
    )

    return f'''
        <div class="{card_class}">
            <div class="package-header">
                <span class="status-line {"error" if is_error else ""}">{escape(str(status))}</span>
                <span class="package-name">{escape(str(name))}</span>
            </div>
            <div class="package-details">
                <span>{size_str}</span>
                {cat_html}
                {archive_html}
            </div>
            {error_html}
            {actions}
        </div>
    '''


def render_packages_content(downloads, pyload_ids=()):
    """Render just the packages content (used for both full page and AJAX refresh).

    `pyload_ids` are the packages pyLoad holds. Deleting those warns differently.
    """
    if downloads is None:
        return '<p class="status-line error">Downloader disconnected</p>'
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
        queue_items = "".join(
            _render_queue_item(item, pyload_ids) for item in quasarr_queue
        )
        queue_html = f"""
            <div class="section">
                <h3>Downloads in progress <span class="count">{len(quasarr_queue)}</span></h3>
                <div class="packages-list">{queue_items}</div>
            </div>
        """

    # Build history section (only if has items)
    history_html = ""
    if quasarr_history:
        history_items = "".join(
            _render_history_item(item, pyload_ids) for item in quasarr_history[:10]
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
            other_items += (
                f'<h4>Queue <span class="count">{len(other_queue)}</span></h4>'
            )
            other_items += "".join(
                _render_queue_item(item, pyload_ids) for item in other_queue
            )
        if other_history:
            other_items += (
                f'<h4>History <span class="count">{len(other_history)}</span></h4>'
            )
            other_items += "".join(
                _render_history_item(item, pyload_ids) for item in other_history[:5]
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
                    <summary id="otherPackagesSummary" data-count="{other_count}">Show {other_count} other package{plural}</summary>
                    <div class="other-packages-content">{other_items}</div>
                </details>
            </div>
        '''

    unavailable = downloads.get("unavailable_backends", [])
    warnings = "".join(
        f'<p class="status-line error">{escape(BACKENDS[name])} unavailable</p>'
        for name in unavailable
        if name in BACKENDS
    )
    empty_html = ""
    if not has_any_content and not unavailable:
        empty_html = '<p class="empty-message">No packages</p>'

    return f"""
        <div class="packages-container">
            {warnings}
            {queue_html}
            {history_html}
            {other_html}
            {empty_html}
        </div>
    """


def render_packages(downloads, deleted, pyload_ids=()):
    if downloads is None:
        return render_centered_html(
            f'<h2>Packages</h2>{render_packages_content(None)}<a href="/">Overview</a>'
        )
    status_message = ""
    if deleted == "1":
        status_message = '<div class="status-message success" data-ui>Package deleted successfully.</div>'
    elif deleted == "pending":
        status_message = '<div class="status-message" data-ui>The package is removed as soon as the downloader allows it.</div>'
    elif deleted == "0":
        status_message = (
            '<div class="status-message error" data-ui>Failed to delete package.</div>'
        )

    packages_content = render_packages_content(downloads, pyload_ids)

    packages_html = f"""
        <div class="section-tools"><h2>Packages</h2>
            <input type="search" id="package-filter" aria-label="Filter packages" placeholder="Filter packages">
        </div>
        <p id="no-packages-found" hidden>No matching packages</p>

        {status_message}

        <div id="slow-warning" class="slow-warning" hidden>Slow connection detected</div>

        <div id="packages-content">
            {packages_content}
        </div>

        <link rel="stylesheet" href="/static/packages.css">


    <script src="/static/packages.js"></script>
    """

    return render_centered_html(packages_html)
