"""Destructive browser actions use a confirmation page for bookmarked URLs."""

from html import escape

from bottle import request, response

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
    if request.path.startswith("/captcha/"):
        return confirm_action(
            "Delete Package?",
            "Remove this package from the CAPTCHA queue? If the download has started, this will also delete its files. pyLoad needs the script from the help page for that.",
            "Delete Package",
            "/captcha",
            package_id,
        )
    return confirm_action(
        "Delete Package?",
        "This will permanently delete the package and all its files. pyLoad needs the script from the help page to delete files. This action cannot be undone!",
        "Delete Package",
        "/packages",
        package_id,
    )
