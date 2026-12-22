"""Destructive browser actions use a confirmation page for bookmarked URLs."""

from html import escape

from bottle import request, response

from quasarr.downloads.backends import pyload
from quasarr.providers import shared_state
from quasarr.providers.auth import browser_action_token
from quasarr.providers.html_templates import render_form


def confirm_action(title, message, label, cancel, package_id=""):
    response.set_header("Cache-Control", "no-store")
    subject = request.query.getunicode("title") or ""
    return render_form(
        title,
        f"""
        <p>{message}</p>
        <p translate="no">{escape(subject)} <code>{escape(package_id)}</code></p>
        <form method="post">
            <input type="hidden" name="csrf" value="{browser_action_token()}">
            <input type="hidden" name="title" value="{escape(subject)}">
            <div class="button-row">
                <a href="{cancel}">Cancel</a>
                <button type="submit" class="btn-primary">{label}</button>
            </div>
        </form>
    """,
    )


def confirm_delete(package_id):
    # The downloader that holds the job counts, not the one selected now.
    in_pyload = pyload.owns(shared_state, package_id)
    if request.path.startswith("/captcha/"):
        return confirm_action(
            "Delete Package?",
            "Remove this package from the CAPTCHA queue? If the download has started, pyLoad deletes its files only if you added the script from the help page."
            if in_pyload
            else "Remove this package from the CAPTCHA queue? If the download has started, this will also delete its files.",
            "Delete Package",
            "/captcha",
            package_id,
        )
    return confirm_action(
        "Delete Package?",
        "This will permanently delete the package. pyLoad deletes its files only if you added the script from the help page. This action cannot be undone!"
        if in_pyload
        else "This will permanently delete the package AND all associated files from disk. This action cannot be undone!",
        "Delete Package" if in_pyload else "Delete Package &amp; Files",
        "/packages",
        package_id,
    )
