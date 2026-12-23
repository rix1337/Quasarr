"""Browser views for the protected package queue."""

from html import escape
from urllib.parse import quote, urlsplit

from quasarr.providers.html_templates import render_centered_html
from quasarr.web import icon

PROVIDERS = {
    "al": "AL",
    "filecrypt": "FileCrypt",
    "hide": "Hide",
    "junkies": "Junkies",
    "he": "HE",
    "keeplinks": "KeepLinks",
    "tolink": "ToLink",
    "custom": "Release Page",
}


def _page(content):
    return render_centered_html(f"""
        <link rel="stylesheet" href="/static/captcha.css">
        <script defer src="/static/captcha.js"></script>
        <h2>CAPTCHAs</h2>
        <div class="captcha-view">{content}</div>
    """)


def result(message, detail="", *, success=False, clear="", remaining=True, count=None):
    """Only a successful transfer or deletion clears the package's attempt history."""
    action = (
        '<a class="queue-action" href="/captcha">Solve another CAPTCHA</a>'
        if success
        else '<a class="queue-action" href="/captcha">Try Again</a>'
    )
    processed = (
        f"<p><span data-ui>Links sent</span> · {int(count)}</p>"
        if count is not None
        else ""
    )
    # A success names the release. A failure gives a reason, which has a translation.
    detail_kind = 'translate="no"' if success else "data-ui"
    return _page(f"""
        <section class="queue-result {"complete" if success else "problem"}" data-clear="{escape(clear)}">
            {icon("captcha" if success else "alert")}
            <h3>{escape(message)}</h3>
            {f"<p {detail_kind}>{escape(str(detail))}</p>" if detail else ""}
            {processed}
            <div class="queue-actions">
                {action if remaining else "<strong>No more CAPTCHAs</strong>" if success else ""}
                <a href="/">Overview</a>
            </div>
        </section>""")


def empty():
    return _page(f"""
        <section class="queue-result complete" id="queue-empty">
            {icon("captcha")}
            <h3>Nothing to solve</h3>
            <p>Packages that need a CAPTCHA will appear here.</p>
            <a href="/packages">View packages</a>
        </section>
        <section id="queue-arrived" class="queue-result" hidden>
            {icon("packages")}
            <h3>CAPTCHA required</h3>
            <a href="/captcha" class="queue-action">Solve now</a>
        </section>""")


def _queue(packages, active):
    if len(packages) < 2:
        return ""
    rows = []
    for key, title in packages:
        name = f'<span translate="no">{escape(title)}</span>'
        if key == active:
            item = f'<span aria-current="true">{name}</span>'
        else:
            item = f'<a href="/captcha?package_id={quote(key, safe="")}">{name}{icon("next")}</a>'
        rows.append(f"<li>{item}</li>")
    return f"""
        <section id="waiting-packages" tabindex="-1">
            <h3><span data-ui>Waiting packages</span> <span>{len(packages)}</span></h3>
            <ol>{"".join(rows)}</ol>
        </section>"""


def challenge(
    provider, package_id, title, destination, original_url, packages, hint, *, csrf
):
    name = PROVIDERS[provider]
    custom = provider == "custom"
    source = ""
    if original_url and urlsplit(original_url).scheme in {"http", "https"}:
        source = f'<a href="{escape(original_url)}" target="_blank" rel="noopener noreferrer">Source</a>'
    queue = _queue(packages, package_id)
    delete = f"/captcha/delete/{quote(package_id, safe='')}?title={quote(title)}"
    script = "/captcha/" + provider + ".user.js"
    custom_step = (
        """<li data-ui>In the template, add your JavaScript under “Your code”. Leave the connection to Quasarr unchanged.</li>"""
        if custom
        else ""
    )
    return _page(f"""
        <div class="challenge" data-package="{escape(package_id)}" data-guide="hide{name}SetupInstructions">
            <section class="challenge-main">
                <div class="queue-meta">
                    {icon("packages")}<span data-ui>Package</span>
                    {'<a href="#waiting-packages">Switch package</a>' if queue else ""}
                </div>
                <h3 translate="no">{escape(title)}</h3>
                <div id="failed-attempts-warning" role="status" hidden>
                    <strong>Still waiting for links</strong>
                    <p>Check that the script is enabled, or paste the links below.</p>
                </div>
                <div class="provider-task">
                    <h4>{"<span data-ui>Release Page</span>" if custom else f'<span translate="no">{name}</span>'}</h4>
                    <p>Open the page and solve the CAPTCHA. The script sends the links back to Quasarr.</p>
                    <details id="setup-guide">
                        <summary>Browser setup</summary>
                        <ol>
                            <li><a href="https://www.tampermonkey.net/" target="_blank" rel="noopener noreferrer">Install Tampermonkey</a></li>
                            <li><a href="{script}" target="_blank" rel="noopener noreferrer">{"Install the userscript template" if custom else "Install the userscript"}</a></li>
                            {custom_step}
                        </ol>
                    </details>
                    <label class="setup-ready">
                        <input id="script-ready" type="checkbox" disabled>
                        <span><span data-ui>I have installed Tampermonkey and the userscript</span>
                            <small id="script-countdown" hidden></small>
                        </span>
                    </label>
                    <button class="btn-primary" type="button" id="open-provider" data-destination="{escape(destination)}" disabled>
                        <span data-ui>{"Open release page" if custom else "Open " + name}</span>{icon("external")}
                    </button>
                </div>
                <details id="manualSubmitDetails">
                    <summary>Enter links manually</summary>
                    <form id="bypass-form" action="/captcha/bypass-submit" method="post" enctype="multipart/form-data">
                        <input type="hidden" name="package_id" value="{escape(package_id)}">
                        <input type="hidden" name="csrf" value="{escape(csrf)}">
                        <label for="links-input">Paste one download link per line.</label>
                        <textarea id="links-input" name="links" rows="5" required spellcheck="false"></textarea>
                        <button class="btn-primary" type="submit">Send to downloader</button>
                    </form>
                </details>
                <div class="queue-actions">
                    {source}
                    <a class="delete-link" href="{escape(delete)}">Delete Package</a>
                </div>
            </section>
            {queue}
        </div>
        {hint}""")


def usage_hint(today, month, minutes):
    return f"""
        <aside id="sponsors-hint" hidden data-today="{today}" data-month="{month}" data-minutes="{minutes}">
            <span>Manual CAPTCHAs today: {today}. Last 30 days: {month}, roughly {minutes} minutes.</span>
            <a href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#automated-captcha-solving" target="_blank" rel="noopener noreferrer" translate="no">Automatic CAPTCHA solving</a>
            <button type="button">Hide for today</button>
        </aside>"""
