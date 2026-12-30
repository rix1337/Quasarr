"""Settings overview, the page of one section, and the status shown for each."""

import json
import re
from html import escape

import quasarr.providers.html_images as images
from quasarr.constants import (
    LINK_PROTECTION_NAMES,
    NOTIFICATION_PROVIDERS,
    TIMEOUT_SLOW_MODE_DEFINITIONS,
    TIMEOUT_SLOW_MODE_MULTIPLIER,
)
from quasarr.providers.html_templates import render_centered_html
from quasarr.providers.notifications.helpers.notification_types import (
    get_notification_type_label,
    get_user_configurable_notification_types,
)
from quasarr.web import icon
from quasarr.web.help import pyload_script_hint
from quasarr.web.layout import json_for_script
from quasarr.web.picker import downloader_picker

# slug, icon, title: one overview row and one page each, in the order of the overview
SECTIONS = (
    ("arr-connection", "api", "Add Quasarr to your apps"),
    ("downloader", "jd", "Downloader"),
    ("radarr", "arr", "Radarr"),
    ("sonarr", "arr", "Sonarr"),
    ("crypters", "crypter", "Link protection services"),
    ("timeouts", "clock", "Wait times"),
    ("notifications", "notifications", "Notifications"),
)
SLUGS = tuple(slug for slug, _, _ in SECTIONS)
TITLES = {slug: title for slug, _, title in SECTIONS}
# the overview groups its rows
GROUPS = (
    ("Your apps", ("arr-connection",)),
    ("Connections", ("downloader",)),
    ("Title lookup", ("radarr", "sonarr")),
    ("Downloads", ("crypters", "timeouts")),
    # a single row needs no heading
    ("", ("notifications",)),
)

# the old overview anchors that settings links and bookmarks still use
LEGACY_ANCHORS = {
    "apiDetails": "arr-connection",
    "urlInput": "arr-connection",
    "apiKeyInput": "arr-connection",
    "jdDetails": "downloader?client=jdownloader",
    "jd-user": "downloader?client=jdownloader",
    "arrDetails": "radarr",
    "radarrUrl": "radarr",
    "radarrApiKey": "radarr",
    "sonarrUrl": "sonarr",
    "sonarrApiKey": "sonarr",
    "crypterDetails": "crypters",
    "notificationsDetails": "notifications",
}


def render_message(key, values=None):
    """The English text of a catalog key; the browser translates it from the same key."""
    values = values or {}

    def value(name, token):
        item = values.get(name, token)
        # a value that is itself a message reads as its own text
        return item["key"] if isinstance(item, dict) else str(item)

    return re.sub(r"\{(\w+)\}", lambda m: value(m[1], m[0]), key)


def message(key, values=None, tag="span", css=""):
    """Interface text that the page language replaces with its own wording."""
    attributes = f' class="{css}"' if css else ""
    if values:
        data = escape(json.dumps(values), quote=True)
        attributes += f' data-values="{data}"'
    text = escape(render_message(key, values))
    return f'<{tag}{attributes} data-msg="{escape(key, quote=True)}">{text}</{tag}>'


def _needed(requirements, name):
    """Sites that cannot work until the service is set up."""
    return [
        site
        for site in requirements
        if name in site["missing"]
        or (name in ("Radarr", "Sonarr") and "Radarr or Sonarr" in site["missing"])
    ]


def _dependents(ctx, name):
    """Sites that work through the service, set up or not. A service cannot go while they stay."""
    configured = {"Radarr": ctx.get("radarr_ok"), "Sonarr": ctx.get("sonarr_ok")}
    names = []
    for site in ctx.get("dependents", []):
        needs = site["requires"]
        other = {"Radarr": "Sonarr", "Sonarr": "Radarr"}.get(name)
        if name in needs or (
            "Radarr or Sonarr" in needs and other and not configured.get(other)
        ):
            names.append(site["name"])
    return names


def settings_status(ctx):
    """State and one sentence per section: {slug: {state, key, values, page_key}}.

    A state is ok (works), warn (needs you, or not set up yet), error (broken: it was set
    up and fails), none (off, optional or not used)
    or None for a row that has no state at all: a preference or a plain value.
    """
    requirements = ctx["requirements"]

    def unused(name):
        # sites that need exactly this service, and sites that are fine with either app
        needed = len([s for s in requirements if name in s["missing"]])
        if needed == 1:
            return ("warn", "Needed by 1 site", None)
        if needed:
            return ("warn", "Needed by {count} sites", {"count": needed})
        if name in ("Radarr", "Sonarr") and any(
            "Radarr or Sonarr" in s["missing"] for s in requirements
        ):
            return ("warn", "Radarr or Sonarr needed", None)
        return ("none", "Not needed", None)

    jd = ctx["jd_status"]
    downloader = ctx.get("downloader_status", {})
    selected = downloader.get("selected")
    if selected is None:
        downloader_summary = ("warn", "Choose a downloader", None)
    elif selected == "haul":
        health = downloader["backends"]["haul"]
        downloader_summary = (
            ("ok", "Haul connected", None)
            if health["ready"]
            else ("error", "Haul · {reason}", {"reason": {"key": health["reason"]}})
        )
    elif selected == "pyload":
        health = downloader["backends"]["pyload"]
        downloader_summary = (
            ("ok", "pyLoad connected", None)
            if health["ready"]
            else ("error", "pyLoad · {reason}", {"reason": {"key": health["reason"]}})
        )
    elif jd["connected"]:
        downloader_summary = (
            "ok",
            "Connected · {device}",
            {"device": jd["device_name"]},
        )
    else:
        # nothing set up yet is amber; an account that is there but does not connect is broken
        downloader_summary = (
            ("error", "Not connected", None)
            if ctx.get("jd_user")
            else ("warn", "Not set up", None)
        )

    def arr(name, configured):
        return ("ok", "Connected", None) if configured else unused(name)

    enabled = ctx["crypters_enabled"]
    on = sum(bool(enabled.get(key, True)) for key in LINK_PROTECTION_NAMES)
    total = len(LINK_PROTECTION_NAMES)

    notification = ctx["notification_settings"]
    providers = [
        name
        for name, ready in (
            ("Discord", notification.get("discord_webhook")),
            (
                "Telegram",
                notification.get("telegram_bot_token")
                and notification.get("telegram_chat_id"),
            ),
            (
                "Pushover",
                notification.get("pushover_api_token")
                and notification.get("pushover_user_key"),
            ),
            (
                "Slack",
                notification.get("slack_bot_token")
                and notification.get("slack_channel_id"),
            ),
        )
        if ready
    ]
    slow_keys = [
        key
        for key in TIMEOUT_SLOW_MODE_DEFINITIONS
        if ctx["timeout_slow_mode_settings"].get(key)
    ]
    slow = len(slow_keys)

    rows = {
        "arr-connection": (None, "Radarr, Sonarr, Lidarr, Magazarr", None),
        "downloader": downloader_summary,
        "radarr": arr("Radarr", ctx["radarr_ok"]),
        "sonarr": arr("Sonarr", ctx["sonarr_ok"]),
        # preferences, not states: they get words and no light
        "crypters": (
            (None, "All {total} used", {"total": total})
            if on == total
            else (None, "{count} of {total} used", {"count": on, "total": total})
        ),
        "notifications": (
            ("ok", "{providers} on", {"providers": ", ".join(providers)})
            if providers
            else ("none", "Off", None)
        ),
        "timeouts": (
            (None, "Normal wait times", None)
            if not slow
            else (
                (
                    None,
                    "Longer for {task}",
                    {"task": {"key": TIMEOUT_STEPS[slow_keys[0]]}},
                )
                if slow == 1
                else (None, "Longer for {count} steps", {"count": slow})
            )
        ),
    }
    from quasarr.api.config.sponsors import settings_available, solving_status

    rows["github"] = (
        solving_status()
        if settings_available()
        else ("warn", "Needs the official Docker image", None)
    )
    status = {
        slug: {"state": state, "key": key, "values": values, "page_key": key}
        for slug, (state, key, values) in rows.items()
    }
    if selected == "jdownloader":
        # The page also shows the other downloaders, so its status names this one.
        status["downloader"]["page_key"] = {
            "ok": "JDownloader connected to {device}",
            "error": "JDownloader not connected",
            "warn": "JDownloader not set up",
        }[downloader_summary[0]]
    return status


def status_text(status, css="status-text"):
    return message(status["key"], status["values"], css=css)


def light(state):
    if not state:
        return ""
    return f'<span class="status-light {state}" aria-hidden="true"></span>'


def render_pager(previous, following, position, total, label):
    """Previous and next page by name, with the position; an end shows no link there."""

    def link(target, direction):
        if not target:
            return "<span></span>"
        href, name, translated = target
        arrow = "‹" if direction == "prev" else "›"
        text = (
            f'<span translate="no">{escape(name)}</span>'
            if not translated
            else f"<span data-ui>{escape(name)}</span>"
        )
        parts = (f'<span aria-hidden="true">{arrow}</span>', text)
        inner = " ".join(parts if direction == "prev" else reversed(parts))
        return (
            f'<a class="pager-{direction}" rel="{direction}" href="{href}">{inner}</a>'
        )

    count = message(
        "{position} of {total}", {"position": position, "total": total}, css="pager-pos"
    )
    return (
        f'<nav class="pager" aria-label="{escape(label)}">'
        f"{link(previous, 'prev')}{count}{link(following, 'next')}</nav>"
    )


def group(rows, title="", foot="", note="", css="", attributes="", title_id=""):
    """An inset grouped list: optional title, rows, an optional live note and a footer."""
    ident = f' id="{title_id}"' if title_id else ""
    heading = (
        f'<h3 class="group-title"{ident} data-ui>{escape(title)}</h3>' if title else ""
    )
    live = (
        f'<p class="group-note" id="{note}" role="status" aria-live="polite"></p>'
        if note
        else ""
    )
    footer = f'<p class="group-foot">{foot}</p>' if foot else ""
    classes = f"group {css}".strip()
    return (
        f'<section class="{classes}"{attributes}>{heading}'
        f'<div class="group-list">{"".join(rows)}</div>{live}{footer}</section>'
    )


def _switch(input_id, checked, labelled_by=""):
    aria = f' aria-labelledby="{labelled_by}"' if labelled_by else ""
    return (
        '<label class="switch">'
        f'<input type="checkbox" role="switch" id="{input_id}"{aria} aria-checked="{"true" if checked else "false"}"{" checked" if checked else ""}>'
        '<span class="switch-slider" aria-hidden="true"></span>'
        "</label>"
    )


def _toggle(input_id, label, checked):
    return (
        f'<label class="row" for="{input_id}"><span class="row-label">{label}</span>'
        f"{_switch(input_id, checked)}</label>"
    )


def _field(
    input_id,
    label,
    value="",
    kind="text",
    placeholder="",
    mono=False,
    extra="",
    secret=False,
):
    """A labelled field. The example sits on its own line under it, not in the field.

    A secret is masked with a Show button and is not offered to the browser's password manager.
    """
    names = ["mono"] if mono else []
    if secret:
        # a text field that is drawn masked: a browser does not offer a generated password for it
        names += ["secret", "masked"]
        extra += ' autocomplete="off" data-secret'
    classes = f' class="{" ".join(names)}"' if names else ""
    reveal = (
        f'<button type="button" class="row-button" data-reveal="{input_id}">{message("Show")}</button>'
        if secret
        else ""
    )
    example = (
        message("Example: {value}", {"value": placeholder}, css="field-example")
        if placeholder
        else ""
    )
    return (
        f'<div class="row row-field"><label class="row-label" for="{input_id}">{label}</label>'
        f'<input id="{input_id}" type="{kind}"{classes} autocapitalize="off" autocorrect="off" spellcheck="false" '
        f'value="{escape(str(value))}"{extra}>{reveal}{example}</div>'
    )


def _form(inner, form_id, css=""):
    """Credentials sit in a form, so Enter in a field does what the Connect or Test row does."""
    classes = f' class="{css}"' if css else ""
    return f'<form id="{form_id}"{classes} autocomplete="off" novalidate>{inner}</form>'


def _connect_label(connected):
    """Connect sets something up; once it is connected the same row checks it again."""
    return "Test connection" if connected else "Connect"


def _action(button_id, label, danger=False, hidden=False, attributes="", submit=False):
    classes = "row row-danger" if danger else "row"
    kind = "submit" if submit else "button"
    return (
        f'<button type="{kind}" class="{classes}" id="{button_id}"{attributes}'
        f"{' hidden' if hidden else ''}>{label}</button>"
    )


def render_settings(ctx):
    from quasarr.api.config.sponsors import render_solving_alert

    status = settings_status(ctx)
    groups = []
    for title, slugs in GROUPS:
        rows = []
        visible = (
            slugs + ("github",)
            if slugs == ("downloader",) and "github" in status
            else slugs
        )
        for slug in visible:
            symbol, label = (
                ("key", "CAPTCHA solving")
                if slug == "github"
                else next(
                    (symbol, name) for key, symbol, name in SECTIONS if key == slug
                )
            )
            entry = status[slug]
            rows.append(f"""
        <a class="row" id="card-{slug}" href="/settings/{slug}" data-slug="{slug}">
            <span class="row-icon">{icon(symbol)}</span>
            <span class="row-label" data-ui>{escape(label)}</span>
            <span class="row-value">{light(entry["state"])}{status_text(entry, "card-status")}</span>
            <span class="row-go" aria-hidden="true">›</span>
        </a>""")
        foot = ""
        if slugs[0] == "radarr":
            foot = message(
                "Quasarr asks Radarr and Sonarr for titles when a site needs them."
            )
            either = sum(
                "Radarr or Sonarr" in site["missing"] for site in ctx["requirements"]
            )
            if either:
                foot += " " + (
                    message("1 site needs Radarr or Sonarr.")
                    if either == 1
                    else message(
                        "{count} sites need Radarr or Sonarr.", {"count": either}
                    )
                )
        groups.append(group(rows, title, foot=foot))
    return render_centered_html(f"""
<link rel="stylesheet" href="/static/dashboard.css">
<div class="dash groups" id="settings-board">
    <h2 class="dash-title" data-ui>Settings</h2>
    {render_solving_alert()}
    {"".join(groups)}
</div>
<script type="application/json" id="settings-config">{json_for_script({"status_url": "/api/settings/status"})}</script>
<script src="/static/settings-status.js"></script>
""")


def _arr_connection(ctx):
    fresh = bool(ctx.get("new_key"))
    steps = group(
        [
            '<div class="row" data-ui>Settings › Indexers › + › Newznab</div>',
            '<div class="row" data-ui>Settings › Download Clients › + › SABnzbd</div>',
            '<div class="row" data-ui>Enter the URL and API key below in both</div>',
        ],
        "In Radarr, Sonarr or Lidarr",
        css="steps",
    ) + group(
        [
            '<div class="row" data-ui>Settings › Quasarr</div>',
            '<div class="row" data-ui>Enter the URL and API key below</div>',
        ],
        "In Magazarr",
        css="steps",
    )
    values = group(
        [
            f"""<div class="row row-field"><label class="row-label" for="urlInput">URL</label>
                <input id="urlInput" class="mono" type="text" readonly value="{escape(str(ctx["internal_address"]))}">
                <button id="copyUrl" type="button" class="row-button">Copy</button></div>""",
            f"""<div class="row row-field"><label class="row-label" for="apiKeyInput">API Key</label>
                <input id="apiKeyInput" class="mono" type="{"text" if fresh else "password"}" readonly value="{escape(str(ctx["api_key"]))}">
                <button id="toggleKey" type="button" class="row-button">{message("Hide" if fresh else "Show")}</button>
                <button id="copyKey" type="button" class="row-button">Copy</button></div>""",
        ],
        "Values",
        note="arr-connection-status" if fresh else "",
    )
    danger = group(
        [_action("confirmRegenerateApiKey", "New API key…", danger=True)],
        foot="Apps that use the old key stop working until you enter the new one.",
    )
    return steps + values + danger


# what each slow-mode switch is about, in the words of what Quasarr is doing
TIMEOUT_TASKS = {
    "search": "Searching",
    "feed": "Reading new releases",
    "download": "Opening download links",
    "session": "Signing in",
    "browser_solver": "Passing security checks",
}


# the same steps in the middle of a sentence
TIMEOUT_STEPS = {
    "search": "searching",
    "feed": "reading new releases",
    "download": "opening download links",
    "session": "signing in",
    "browser_solver": "passing security checks",
}


def _timeout_seconds(timeout_data):
    base = int(timeout_data["base_seconds"])
    slow = int(timeout_data.get("slow_seconds", base * TIMEOUT_SLOW_MODE_MULTIPLIER))
    return base, slow


def _timeouts(ctx):
    settings = ctx["timeout_slow_mode_settings"]
    rows = []
    for timeout_key, timeout_data in TIMEOUT_SLOW_MODE_DEFINITIONS.items():
        base, slow = _timeout_seconds(timeout_data)
        name = TIMEOUT_TASKS.get(timeout_key, timeout_data["label"])
        rows.append(
            f"""<label class="row" for="timeout-slow-{timeout_key}">
                <span class="row-text"><span class="row-label" data-ui>{escape(name)}</span>
                {message("{base} s → {slow} s", {"base": base, "slow": slow}, css="row-sub-text")}</span>
                {_switch(f"timeout-slow-{timeout_key}", settings.get(timeout_key))}
            </label>"""
        )
    return group(
        rows,
        note="timeout-slow-mode-status",
        foot=(
            "<span data-ui>Slow mode gives a site more time to respond. Manual searches may take longer.</span> "
            "<span data-ui>Applies to every site.</span>"
        ),
    )


def _haul_settings(ctx, active):
    actions = []
    if active or ctx.get("haul_url"):
        actions.append(_action("save-haul", "Save Haul connection", submit=True))
    if not active:
        actions.append(
            _action(
                "select-haul",
                "Validate and use Haul",
                submit=True,
                attributes=' data-activate="true"',
            )
        )
    return _form(
        group(
            [
                _field("haul-url", "Haul base URL", ctx.get("haul_url", ""), "url"),
                _field(
                    "haul-token",
                    "API token",
                    "",
                    "password",
                    extra=' autocomplete="new-password"',
                ),
                *actions,
            ],
            note="haul-status",
            foot=(
                "<span data-ui>Leave the token blank to keep the saved token.</span> "
                if ctx.get("haul_url")
                else ""
            )
            + "<span data-ui>Your apps must see Haul's completed folder under the same path as Haul.</span> "
            "<span data-ui>Haul extracts the downloads from Quasarr and deletes their archives. Your other downloads in Haul keep your settings.</span>",
        ),
        "haul-form",
    )


def _pyload_settings(ctx, active):
    actions = []
    if active or ctx.get("pyload_url"):
        actions.append(_action("save-pyload", "Save pyLoad connection", submit=True))
    if not active:
        actions.append(
            _action(
                "select-pyload",
                "Validate and use pyLoad",
                submit=True,
                attributes=' data-activate="true"',
            )
        )
    return _form(
        group(
            [
                _field(
                    "pyload-url", "pyLoad base URL", ctx.get("pyload_url", ""), "url"
                ),
                _field(
                    "pyload-token",
                    "API key",
                    "",
                    "password",
                    extra=' autocomplete="new-password"',
                ),
                *actions,
            ],
            note="pyload-status",
            foot=(
                (
                    "<span data-ui>Leave the API key blank to keep the saved one.</span> "
                    if ctx.get("pyload_url")
                    else '<span data-ui>Create an API key in pyLoad under</span> <code translate="no">Settings → Users → Manage API Keys</code>. '
                )
                + "<span data-ui>Your apps must see pyLoad's download folder under the same path as pyLoad.</span> "
                "<span data-ui>When you use pyLoad, Quasarr turns on automatic extraction and the deletion of extracted archives. This affects every download in that pyLoad instance, not only those from Quasarr.</span>"
            ),
        )
        + pyload_script_hint(),
        "pyload-form",
    )


def _jdownloader(ctx, active):
    configured = all(ctx[key] for key in ("jd_user", "jd_pass", "jd_device"))
    select = (
        [
            _action(
                "select-jdownloader",
                "Use JDownloader",
                attributes="" if configured else " disabled",
            )
        ]
        if not active
        else []
    )
    account = _form(
        group(
            [
                _field(
                    "jd-user",
                    "E-Mail",
                    ctx["jd_user"],
                    placeholder="user@example.org",
                    extra=' autocomplete="off"',
                ),
                _field(
                    "jd-pass",
                    "Password",
                    ctx["jd_pass"],
                    "password",
                    extra=' autocomplete="new-password"',
                ),
                _action(
                    "verifyJDCredentials",
                    _connect_label(ctx["jd_status"]["connected"]),
                    submit=True,
                ),
                *select,
            ],
            note="jd-status",
            foot="JDownloader must be running and signed in to My JDownloader.",
        ),
        "jd-form",
    )
    device = group(
        ['<div id="jd-devices" role="radiogroup" aria-label="Select Instance"></div>'],
        "Device",
        note="jd-save-status",
        foot=(
            "Quasarr sends downloads to this device."
            if active
            else "Downloads use this device when JDownloader is selected."
        ),
        attributes=' id="jd-device-section" hidden',
    )
    return (
        f'<input type="hidden" id="jd-current-device" value="{escape(str(ctx["jd_device"]))}">'
        + account
        + device
        + ("" if active else _disconnect("jdClearBtn", configured, [], "JDownloader"))
    )


def _downloader(ctx, client):
    selected = ctx.get("downloader_status", {}).get("selected")
    forms = {
        "jdownloader": _jdownloader,
        "haul": _haul_settings,
        "pyload": _pyload_settings,
    }
    name = client if client in forms else selected or "jdownloader"
    return downloader_picker(
        name,
        forms[name](ctx, name == selected),
        "/settings/downloader?client={}",
        selected,
    )


def _locked(names, name):
    """Why Disconnect is off: the sites that work through the service."""
    return message(
        "Remove {sites} first. They need {name}.",
        {"sites": ", ".join(names), "name": name},
    )


def _disconnect(button_id, connected, dependents, name):
    """A red Disconnect row. While sites need the service it stays, off, with the reason under it."""
    return group(
        [
            _action(
                button_id,
                "Disconnect",
                danger=True,
                attributes=' disabled data-locked="true"' if dependents else "",
            )
        ],
        foot=_locked(dependents, name) if dependents else "",
        attributes="" if connected else " hidden",
        css="locked" if dependents else "",
    )


def _arr(ctx, name):
    lower = name.lower()
    example = "7878" if name == "Radarr" else "8989"
    connection = _form(
        group(
            [
                _field(
                    f"{lower}Url",
                    "URL",
                    ctx[f"{lower}_url"],
                    placeholder=f"http://192.168.0.1:{example}",
                    mono=True,
                ),
                _field(
                    f"{lower}ApiKey",
                    "API Key",
                    ctx[f"{lower}_api_key"],
                    mono=True,
                    secret=True,
                ),
                _action(
                    f"{lower}SaveBtn",
                    _connect_label(bool(ctx[f"{lower}_ok"])),
                    submit=True,
                ),
            ],
            note=f"{lower}-save-status",
            foot=(
                f"<span data-ui>This lets Quasarr look up titles. To make {name} search with Quasarr, see</span> "
                '<a href="/settings/arr-connection"><span data-ui>Add Quasarr to your apps</span> ›</a><br>'
                "<span data-ui>For a site that supports both Radarr and Sonarr, either app is enough.</span>"
            ),
        ),
        f"{lower}-form",
    )
    return connection + _disconnect(
        f"{lower}ClearBtn", ctx[f"{lower}_ok"], _dependents(ctx, name), name
    )


def _crypters(ctx):
    rows = [
        _toggle(
            f"crypter-enabled-{crypter_key}",
            f'<span class="setting-row-title">{crypter_name}</span>',
            ctx["crypters_enabled"].get(crypter_key, True),
        )
        for crypter_key, crypter_name in LINK_PROTECTION_NAMES.items()
    ]
    return group(
        rows,
        "Use",
        note="crypter-status",
        foot="These services protect download links with a CAPTCHA. Switch one off and Quasarr skips releases that only use it, so your apps pick another one. Packages already waiting stay in the queue.",
    )


CHANNELS = (
    (
        "discord",
        "Discord",
        images.discord,
        (
            (
                "notification-discord-webhook",
                "Webhook URL",
                "discord_webhook",
                "https://discord.com/api/webhooks/...",
            ),
        ),
    ),
    (
        "telegram",
        "Telegram",
        images.telegram,
        (
            (
                "notification-telegram-token",
                "Bot Token",
                "telegram_bot_token",
                "123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ",
            ),
            (
                "notification-telegram-chat-id",
                "Chat ID",
                "telegram_chat_id",
                "987654321",
            ),
        ),
    ),
    (
        "pushover",
        "Pushover",
        images.pushover,
        (
            (
                "notification-pushover-token",
                "Application API Token",
                "pushover_api_token",
                "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5",
            ),
            (
                "notification-pushover-user-key",
                "User or Group Key",
                "pushover_user_key",
                "u1v2w3x4y5z6a7b8c9d0e1f2g3h4i5",
            ),
        ),
    ),
    (
        "slack",
        "Slack",
        images.slack,
        (
            ("notification-slack-token", "Bot Token", "slack_bot_token", "xoxb-..."),
            (
                "notification-slack-channel-id",
                "Channel ID",
                "slack_channel_id",
                "C1234567890",
            ),
        ),
    ),
)


def _channel_ready(provider, settings):
    get = settings.get
    return bool(
        {
            "discord": get("discord_webhook"),
            "telegram": get("telegram_bot_token") and get("telegram_chat_id"),
            "pushover": get("pushover_api_token") and get("pushover_user_key"),
            "slack": get("slack_bot_token") and get("slack_channel_id"),
        }[provider]
    )


def _sentence(label):
    """An event name in sentence case; names such as CAPTCHA and Quasarr keep their capitals."""
    first, *rest = label.split()
    return " ".join(
        [first]
        + [
            word.lower() if word[0].isupper() and word[1:].islower() else word
            for word in rest
        ]
    )


def _notifications(ctx):
    settings = ctx["notification_settings"]
    cases = [
        (
            notification_type.value,
            _sentence(get_notification_type_label(notification_type)),
        )
        for notification_type in get_user_configurable_notification_types()
    ]
    toggles = settings.get("toggles")
    if not isinstance(toggles, dict):
        toggles = {}
    silent = settings.get("silent")
    if not isinstance(silent, dict):
        silent = {}

    rows, events = [], []
    for provider, name, logo, fields in CHANNELS:
        ready = _channel_ready(provider, settings)
        state = light("ok" if ready else "none") + message(
            "On" if ready else "Off", css="channel-state"
        )
        inputs = [
            _field(
                input_id,
                label,
                settings.get(key) or "",
                placeholder=placeholder,
                mono=True,
                secret=key not in ("telegram_chat_id", "slack_channel_id"),
            )
            for input_id, label, key, placeholder in fields
        ]
        panel = (
            f'<form class="row-panel" id="panel-{provider}" autocomplete="off" novalidate hidden>'
            + "".join(inputs)
            + _action(
                f"test-{provider}",
                "Test and save" if ready else "Test and turn on",
                attributes=f' data-test-provider="{provider}"',
                submit=True,
            )
            + f'<p class="group-note" id="notification-{provider}-status" role="status" aria-live="polite"></p>'
            + _action(f"clear-{provider}", "Remove", danger=True, hidden=not ready)
            + "</form>"
        )
        rows.append(
            f'<button type="button" class="row" id="channel-{provider}" aria-expanded="false" '
            f'aria-controls="panel-{provider}" data-provider="{provider}">'
            f'<img src="{logo}" type="image/webp" alt="" class="inline-icon"/>'
            f'<span class="row-label" data-ui>{name}</span><span class="row-value">{state}</span>'
            f'<span class="row-go" aria-hidden="true">›</span></button>' + panel
        )
        provider_toggles = toggles.get(provider, {})
        provider_silent = silent.get(provider, {})
        event_rows, silent_rows = [], []
        any_on = any(provider_toggles.get(key, True) for key, _ in cases)
        for case_key, case_label in cases:
            enabled = provider_toggles.get(case_key, True)
            base = f"notif-{provider}-{case_key}"
            # one switch per event; silent delivery is its own list below, of the events that are on
            event_rows.append(
                f'<label class="row" for="{base}"><span class="row-label" id="{base}-label" data-ui>{case_label}</span>'
                f"{_switch(base, enabled)}</label>"
            )
            silent_rows.append(
                f'<label class="row" id="silent-row-{provider}-{case_key}" for="{base}-silent"{"" if enabled else " hidden"}>'
                f'<span class="row-label" id="{base}-silent-label" data-ui>{case_label}</span>'
                + _switch(
                    f"{base}-silent",
                    provider_silent.get(case_key, False),
                    f"silent-title-{provider} {base}-silent-label",
                )
                + "</label>"
            )
        events.append(
            group(
                event_rows,
                f"{name} sends",
                attributes=f' id="events-{provider}"{"" if ready else " hidden"}',
            )
            + group(
                silent_rows,
                f"{name}: deliver silently",
                title_id=f"silent-title-{provider}",
                attributes=f' id="silent-{provider}"{"" if ready and any_on and provider != "slack" else " hidden"}',
            )
        )
    channels = group(
        rows,
        "Channels",
        note="notification-save-status",
        foot="Choose where to receive notifications.",
    )
    return channels + "".join(events)


def _script_config(ctx):
    return {
        "jd_connected": bool(ctx["jd_status"]["connected"]),
        "selected_downloader": ctx.get("downloader_status", {}).get("selected"),
        "required_by": {name: _dependents(ctx, name) for name in ("Radarr", "Sonarr")},
        "notification_cases": [
            notification_type.value
            for notification_type in get_user_configurable_notification_types()
        ],
        "timeout_slow_mode_keys": list(TIMEOUT_SLOW_MODE_DEFINITIONS),
        "notification_providers": NOTIFICATION_PROVIDERS,
        "link_protection_keys": list(LINK_PROTECTION_NAMES),
        "status_url": "/api/settings/status",
    }


def render_settings_page(slug, ctx, client=None):
    """One section's groups under a header with its current status and a pager."""
    title = TITLES[slug]
    body = {
        "arr-connection": _arr_connection,
        "downloader": lambda c: _downloader(c, client),
        "radarr": lambda c: _arr(c, "Radarr"),
        "sonarr": lambda c: _arr(c, "Sonarr"),
        "crypters": _crypters,
        "notifications": _notifications,
        "timeouts": _timeouts,
    }[slug](ctx)
    status = settings_status(ctx)[slug]
    index = SLUGS.index(slug)

    def neighbour(offset):
        if not 0 <= index + offset < len(SLUGS):
            return None
        other = SLUGS[index + offset]
        return (f"/settings/{other}", TITLES[other], True)

    pager = render_pager(
        neighbour(-1),
        neighbour(1),
        index + 1,
        len(SLUGS),
        "Previous and next section",
    )
    # a preference has words and no light; the page that only shows values has no status line
    state = (
        f'<p class="page-status" id="page-status">{light(status["state"])}'
        f"{message(status['page_key'], status['values'])}</p>"
        if slug != "arr-connection"
        else '<p class="page-status" id="page-status" hidden></p>'
    )
    return render_centered_html(f"""
<link rel="stylesheet" href="/static/dashboard.css">
<div class="dash groups settings-page" id="settings-page" data-slug="{slug}"{' data-fresh="true"' if ctx.get("new_key") and slug == "arr-connection" else ""}>
    <nav class="crumbs" aria-label="Settings">
        <a href="/settings" class="crumb-up"><span aria-hidden="true">‹</span> <span data-ui>Settings</span></a>
    </nav>
    <header class="page-head">
        <h2 class="page-title" data-ui>{escape(title)}</h2>
        {state}
    </header>
    <div class="settings-body">{body}
    </div>
    {pager}
</div>
<script type="application/json" id="settings-config">{json_for_script(_script_config(ctx))}</script>
<script src="/static/settings.js"></script>
""")
