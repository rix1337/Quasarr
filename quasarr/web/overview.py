# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from html import escape

import quasarr.providers.html_images as images
from quasarr.api.jdownloader import get_jdownloader_status
from quasarr.constants import (
    LINK_PROTECTION_NAMES,
    NOTIFICATION_PROVIDERS,
    TIMEOUT_SLOW_MODE_DEFINITIONS,
    TIMEOUT_SLOW_MODE_MULTIPLIER,
)
from quasarr.providers import shared_state
from quasarr.providers.auth import (
    show_logout_link,
)
from quasarr.providers.hostname_issues import get_all_hostname_issues
from quasarr.providers.html_templates import (
    json_for_script,
    render_button,
    render_centered_html,
)
from quasarr.providers.notifications.helpers.notification_types import (
    get_notification_type_label,
    get_user_configurable_notification_types,
)
from quasarr.search.sources.helpers import (
    get_login_required_hostnames,
    get_radarr_required_hostnames,
    get_sonarr_required_hostnames,
)
from quasarr.storage.config import Config
from quasarr.storage.custom_sources import get_custom_sources
from quasarr.storage.setup.arr import missing_arr_client_requirement
from quasarr.storage.setup.radarr import is_radarr_configured
from quasarr.storage.setup.sonarr import is_sonarr_configured
from quasarr.storage.sqlite_database import DataBase
from quasarr.web import icon


def render_overview():
    pending = shared_state.get_db("protected").count_keys()
    api_key = Config("API").get("key")

    # Get JDownloader status and modal script
    jd_status = get_jdownloader_status(shared_state)

    # Get JDownloader config for the inline form
    jd_config = Config("JDownloader")
    jd_user = jd_config.get("user") or ""
    jd_pass = jd_config.get("password") or ""
    jd_device = jd_config.get("device") or ""

    # Calculate hostname status
    hostnames_config = Config("Hostnames")
    skip_login_db = DataBase("skip_login")
    hostname_issues = get_all_hostname_issues()

    working_count = 0
    total_count = 0

    radarr_required = set(get_radarr_required_hostnames())
    radarr_ok = is_radarr_configured(shared_state)
    sonarr_required = set(get_sonarr_required_hostnames())
    sonarr_ok = is_sonarr_configured(shared_state)

    for site_key in shared_state.values["sites"]:
        shorthand = site_key.lower()
        current_value = hostnames_config.get(shorthand)

        # Skip unset hostnames and skipped logins
        if not current_value:
            continue
        if shorthand in get_login_required_hostnames():
            skip_val = skip_login_db.retrieve(shorthand)
            if skip_val and str(skip_val).lower() == "true":
                continue
        # This hostname counts toward total
        total_count += 1

        # Check if it's working (no issues and dependencies met)
        if shorthand in hostname_issues:
            continue
        if missing_arr_client_requirement(
            shorthand, radarr_required, sonarr_required, radarr_ok, sonarr_ok
        ):
            continue
        working_count += 1

    for custom_key in get_custom_sources():
        total_count += 1
        if custom_key not in hostname_issues:
            working_count += 1

    # Determine status
    if total_count == 0:
        hostname_status_class = "error"
        hostname_status_text = "No sites added"
    elif working_count == 0:
        hostname_status_class = "error"
        hostname_status_text = f"0/{total_count} sites working"
    elif working_count < total_count:
        hostname_status_class = "warning"
        hostname_status_text = f"{working_count}/{total_count} sites working"
    else:
        hostname_status_class = "success"
        hostname_status_text = f"{working_count}/{total_count} sites working"

    # Status bars
    status_bars = f"""
        <div class="status-bar">
            <span class="status-pill {jd_status["status_class"]}"
                  title="JDownloader Status">
                <span class="service-name" translate="no">JDownloader</span>
                {jd_status["status_text"].removeprefix("✅ ").removeprefix("❌ ")}
            </span>
            <span class="status-pill {hostname_status_class}"
                  title="Sites status">
                <span class="service-name" data-ui>Sites</span>
                {hostname_status_text}
            </span>
        </div>
    """

    # FlareSolverr status
    skip_flaresolverr_db = DataBase("skip_flaresolverr")
    is_flaresolverr_skipped = skip_flaresolverr_db.retrieve("skipped")
    flaresolverr_url = Config("FlareSolverr").get("url") or ""

    # Radarr settings
    radarr_config = Config("Radarr")
    radarr_url = radarr_config.get("url") or ""
    radarr_api_key = radarr_config.get("api_key") or ""

    # Sonarr settings
    sonarr_config = Config("Sonarr")
    sonarr_url = sonarr_config.get("url") or ""
    sonarr_api_key = sonarr_config.get("api_key") or ""

    flaresolverr_warning = ""
    if is_flaresolverr_skipped:
        flaresolverr_warning = """
        <div class="alert alert-warning" style="margin-bottom: 15px; padding: 10px;">
            <span style="font-size: 0.9em;">⚠️ flaresolverr-next setup was skipped. Some sites may not work.</span>
        </div>
        """

    notification_cases = [
        (
            notification_type.value,
            get_notification_type_label(notification_type),
        )
        for notification_type in get_user_configurable_notification_types()
    ]

    notification_settings = shared_state.values.get("notification_settings", {})
    notification_toggles = notification_settings.get("toggles")
    if not isinstance(notification_toggles, dict):
        notification_toggles = {provider: {} for provider in NOTIFICATION_PROVIDERS}
    notification_silent = notification_settings.get("silent")
    if not isinstance(notification_silent, dict):
        notification_silent = {provider: {} for provider in NOTIFICATION_PROVIDERS}

    discord_webhook = notification_settings.get("discord_webhook") or ""
    telegram_bot_token = notification_settings.get("telegram_bot_token") or ""
    telegram_chat_id = notification_settings.get("telegram_chat_id") or ""
    pushover_api_token = notification_settings.get("pushover_api_token") or ""
    pushover_user_key = notification_settings.get("pushover_user_key") or ""

    notification_cases_data = [case_key for case_key, _ in notification_cases]
    timeout_slow_mode_keys_data = list(TIMEOUT_SLOW_MODE_DEFINITIONS.keys())
    timeout_slow_mode_definitions_data = {
        timeout_key: {
            "base_seconds": int(timeout_data["base_seconds"]),
            "slow_seconds": int(
                timeout_data.get(
                    "slow_seconds",
                    timeout_data["base_seconds"] * TIMEOUT_SLOW_MODE_MULTIPLIER,
                )
            ),
        }
        for timeout_key, timeout_data in TIMEOUT_SLOW_MODE_DEFINITIONS.items()
    }
    timeout_slow_mode_settings = shared_state.values.get("timeout_slow_mode", {})
    if not isinstance(timeout_slow_mode_settings, dict):
        timeout_slow_mode_settings = {}

    def render_switch(input_id, checked):
        return (
            '<label class="switch">'
            f'<input type="checkbox" id="{input_id}" {checked}>'
            '<span class="switch-slider" aria-hidden="true"></span>'
            "</label>"
        )

    def render_notification_toggle_rows(provider):
        provider_toggles = notification_toggles.get(provider, {})
        provider_silent = notification_silent.get(provider, {})
        cells = [
            '<div class="notification-toggle-header">Notification</div>',
            '<div class="notification-toggle-header toggle-cell">Enabled</div>',
            '<div class="notification-toggle-header toggle-cell">Silent</div>',
        ]
        for case_key, case_label in notification_cases:
            enabled_checked = "checked" if provider_toggles.get(case_key, True) else ""
            silent_checked = "checked" if provider_silent.get(case_key, False) else ""
            cells.append(
                f"""
                <div class="notification-toggle-label">{case_label}</div>
                <div class="notification-toggle-input toggle-cell">
                    {render_switch(f"notif-{provider}-{case_key}", enabled_checked)}
                </div>
                <div class="notification-toggle-input toggle-cell">
                    {render_switch(f"notif-{provider}-{case_key}-silent", silent_checked)}
                </div>
                """
            )
        return '<div class="notification-toggle-grid">' + "".join(cells) + "</div>"

    discord_toggle_rows = render_notification_toggle_rows("discord")
    telegram_toggle_rows = render_notification_toggle_rows("telegram")
    pushover_toggle_rows = render_notification_toggle_rows("pushover")
    notification_providers_data = NOTIFICATION_PROVIDERS

    timeout_slow_mode_cells = [
        '<div class="notification-toggle-header">Timeout</div>',
        '<div class="notification-toggle-header toggle-cell">Slow Mode</div>',
    ]
    for timeout_key, timeout_data in TIMEOUT_SLOW_MODE_DEFINITIONS.items():
        timeout_label = timeout_data["label"]
        checked = "checked" if timeout_slow_mode_settings.get(timeout_key) else ""
        timeout_slow_mode_cells.append(
            f"""
            <div class="notification-toggle-label">
                {timeout_label}
                <div class="timeout-slow-mode-value" id="timeout-slow-mode-value-{timeout_key}"></div>
            </div>
            <div class="notification-toggle-input toggle-cell">
                {render_switch(f"timeout-slow-{timeout_key}", checked)}
            </div>
            """
        )
    timeout_slow_mode_rows = (
        '<div class="notification-toggle-grid timeout-toggle-grid">'
        + "".join(timeout_slow_mode_cells)
        + "</div>"
    )

    crypters_enabled = shared_state.values.get("crypters_enabled") or {}
    link_protection_cells = [
        '<div class="notification-toggle-header">Crypter</div>',
        '<div class="notification-toggle-header toggle-cell">Enabled</div>',
    ]
    for crypter_key, crypter_name in LINK_PROTECTION_NAMES.items():
        checked = "checked" if crypters_enabled.get(crypter_key, True) else ""
        link_protection_cells.append(
            f"""
            <div class="notification-toggle-label">
                <span class="setting-row-title">{crypter_name}</span>
            </div>
            <div class="notification-toggle-input toggle-cell">
                {render_switch(f"crypter-enabled-{crypter_key}", checked)}
            </div>
            """
        )
    link_protection_rows = (
        '<div class="notification-toggle-grid timeout-toggle-grid">'
        + "".join(link_protection_cells)
        + "</div>"
    )
    link_protection_keys_data = list(LINK_PROTECTION_NAMES)

    settings = {
        "notification_cases": notification_cases_data,
        "timeout_slow_mode_keys": timeout_slow_mode_keys_data,
        "timeout_slow_mode_definitions": timeout_slow_mode_definitions_data,
        "notification_providers": notification_providers_data,
        "link_protection_keys": link_protection_keys_data,
    }
    info = f"""
    <h1><img src="{images.logo}" type="image/webp" alt="Quasarr logo" class="logo"/>Quasarr</h1>

    <h2 class="overview">Overview</h2>
    <a id="captcha-action" href="/captcha" {"hidden" if not pending else ""}>
        {icon("captcha")}<strong data-ui>CAPTCHA required</strong>
        <span class="captcha-count">{pending}</span><span data-ui>Solve now</span>
    </a>
    {status_bars}

    <div class="settings-workspace">
      <div class="settings-index">
        <h3 class="settings-title">Settings</h3>
        <nav id="settings-menu" aria-label="Settings"></nav>
      </div>
      <div class="settings-panels">
    <div class="section">
        <details id="apiDetails">
            <summary id="apiSummary">{icon("api")}<span data-ui>API</span></summary>
            <div class="api-settings">
                <p class="api-hint">Use these settings for <strong>Newznab Indexer</strong> and <strong>SABnzbd Download Client</strong> in Radarr/Sonarr</p>

                <div class="input-group">
                    <label>URL</label>
                    <div class="input-row">
                        <input id="urlInput" type="text" readonly value="{escape(str(shared_state.values["internal_address"]))}" />
                        <button id="copyUrl" type="button">Copy</button>
                    </div>
                </div>

                <div class="input-group">
                    <label>API Key</label>
                    <div class="input-row">
                        <input id="apiKeyInput" type="password" readonly value="{escape(str(api_key))}" />
                        <button id="toggleKey" type="button">Show</button>
                        <button id="copyKey" type="button">Copy</button>
                    </div>
                </div>

                <p style="margin-top: 15px;">
                    {render_button("Regenerate API Key", "secondary", {"onclick": "confirmRegenerateApiKey()"})}
                </p>

                <div class="timeout-slow-mode-section">
                    <label class="timeout-slow-mode-heading">Timeouts</label>
                    <p class="api-hint">
                        By default, Quasarr uses strict request timeouts so manual searches stay within a reasonable timeframe.
                        Enable slow mode only if you are willing to wait longer on slow sites.
                    </p>
                    <div class="notification-toggle-list">
                        {timeout_slow_mode_rows}
                    </div>
                    <div id="timeout-slow-mode-status" class="notification-status"></div>
                    <p class="timeout-slow-mode-actions">{render_button("Save Timeout Settings", "primary", {"onclick": "saveTimeoutSlowModeSettings()", "type": "button", "id": "timeoutSlowModeSaveBtn"})}</p>
                </div>
            </div>
        </details>
    </div>

    <div class="section">
        <details id="jdDetails">
            <summary id="jdSummary">{icon("jd")}<span data-ui>JDownloader</span></summary>
            <div class="api-settings">
                <p class="api-hint"><strong>JDownloader must be running and connected to My JDownloader!</strong></p>

                <div id="jd-login-section">
                    <div class="input-group">
                        <label>E-Mail</label>
                        <div class="input-row">
                            <input type="text" id="jd-user" placeholder="user@example.org" value="{escape(str(jd_user))}">
                        </div>
                    </div>
                    <div class="input-group">
                        <label>Password</label>
                        <div class="input-row">
                            <input type="password" id="jd-pass" placeholder="Password" value="{escape(str(jd_pass))}">
                        </div>
                    </div>
                    <div id="jd-status" style="margin-bottom: 10px; font-size: 0.9em; min-height: 1.2em;"></div>
                    <p>{render_button("Verify Credentials", "primary", {"onclick": "verifyJDCredentials()"})}</p>
                </div>

                <div id="jd-device-section" style="display:none; margin-top: 15px; border-top: 1px solid var(--card-border, #dee2e6); padding-top: 15px;">
                    <input type="hidden" id="jd-current-device" value="{escape(str(jd_device))}">
                    <div class="input-group">
                        <label>Select Instance</label>
                        <div class="input-row">
                            <select id="jd-device-select" style="flex:1; padding:8px; border-radius:4px; border:1px solid var(--input-border, #ced4da); background:var(--input-bg, #e9ecef); color:var(--fg-color, #212529);"></select>
                        </div>
                    </div>
                    <div id="jd-save-status" style="margin-bottom: 10px; font-size: 0.9em; min-height: 1.2em;"></div>
                    <p>{render_button("Save", "primary", {"onclick": "saveJDSettings()"})}</p>
                </div>
            </div>
        </details>
    </div>

    <div class="section">
        <details id="flaresolverrDetails">
            <summary id="flaresolverrSummary">{icon("flaresolverr")}<span data-ui>FlareSolverr</span></summary>
            <div class="api-settings">
                {flaresolverr_warning}
                <p class="api-hint">
                    <a href="https://github.com/rix1337/flaresolverr-next" target="_blank">flaresolverr-next</a>
                    must be running and reachable to Quasarr for some sites to work.
                </p>

                <form action="/api/flaresolverr" method="post" onsubmit="return handleFlareSolverrSubmit(this)">
                    <div class="input-group">
                        <label for="fsUrl">URL</label>
                        <div class="input-row">
                            <input type="text" id="fsUrl" autocapitalize="off" autocorrect="off" spellcheck="false" name="url" placeholder="http://192.168.0.1:8191/v1" value="{escape(str(flaresolverr_url))}">
                            <button type="submit" id="fsSubmitBtn">Save</button>
                        </div>
                    </div>
                </form>
            </div>
        </details>
    </div>

    <div class="section">
        <details id="arrDetails">
            <summary id="arrSummary">{icon("arr")}<span data-ui>Metadata Lookup</span></summary>
            <div class="api-settings">
                <p class="api-hint">
                    Required for configured movie or TV sources. Configure the client(s) you use.
                </p>

                <div class="notification-provider-card">
                    <h4>🎬 Radarr</h4>
                    <p class="api-hint">Look up movie metadata via Radarr's API.</p>
                    <div class="input-group">
                        <label for="radarrUrl">URL</label>
                        <div class="input-row">
                            <input type="text" id="radarrUrl" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="http://192.168.0.1:7878" value="{escape(str(radarr_url))}">
                        </div>
                    </div>
                    <div class="input-group">
                        <label for="radarrApiKey">API Key</label>
                        <div class="input-row">
                            <input type="password" id="radarrApiKey" placeholder="Radarr API key" value="{escape(str(radarr_api_key))}">
                        </div>
                    </div>
                    <div id="radarr-save-status" class="notification-status"></div>
                    <p>
                        {render_button("Save Radarr Settings", "primary", {"onclick": "saveRadarrSettings()", "type": "button", "id": "radarrSaveBtn"})}
                        {render_button("Clear", "secondary", {"onclick": "confirmClearRadarrSettings()", "type": "button", "id": "radarrClearBtn"})}
                    </p>
                </div>

                <div class="notification-provider-card">
                    <h4>📺 Sonarr</h4>
                    <p class="api-hint">Look up series metadata via Sonarr's API.</p>
                    <div class="input-group">
                        <label for="sonarrUrl">URL</label>
                        <div class="input-row">
                            <input type="text" id="sonarrUrl" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="http://192.168.0.1:8989" value="{escape(str(sonarr_url))}">
                        </div>
                    </div>
                    <div class="input-group">
                        <label for="sonarrApiKey">API Key</label>
                        <div class="input-row">
                            <input type="password" id="sonarrApiKey" placeholder="Sonarr API key" value="{escape(str(sonarr_api_key))}">
                        </div>
                    </div>
                    <div id="sonarr-save-status" class="notification-status"></div>
                    <p>
                        {render_button("Save Sonarr Settings", "primary", {"onclick": "saveSonarrSettings()", "type": "button", "id": "sonarrSaveBtn"})}
                        {render_button("Clear", "secondary", {"onclick": "confirmClearSonarrSettings()", "type": "button", "id": "sonarrClearBtn"})}
                    </p>
                </div>
            </div>
        </details>
    </div>

    <div class="section">
        <details id="crypterDetails">
            <summary id="crypterSummary">{icon("crypter")}<span data-ui>Crypter Kill Switches</span></summary>
            <div class="api-settings">
                <div class="notification-provider-card">
                    {link_protection_rows}
                </div>
                <p class="api-hint setting-row-hint">
                    If a crypter stops working, switch it off here. New grabs that only have links from it will fail, so *arr can try another release. Packages already waiting for a CAPTCHA stay in the queue.
                </p>
                <div id="crypter-status" class="notification-status"></div>
                <p>{render_button("Save Kill Switches", "primary", {"onclick": "saveCrypterSettings()", "type": "button", "id": "crypterSaveBtn"})}</p>
            </div>
        </details>
    </div>

    <div class="section">
        <details id="notificationsDetails">
            <summary id="notificationsSummary">{icon("notifications")}<span data-ui>Notifications</span></summary>
            <div class="api-settings">
                <p class="api-hint">
                    It is recommended to configure one provider below for an optimal user experience.
                </p>

                <div class="notification-provider-card">
                    <h4><img src="{images.discord}" type="image/webp" alt="Discord logo" class="inline-icon"/> Discord</h4>
                    <div class="input-group">
                        <label for="notification-discord-webhook">Webhook URL</label>
                        <div class="input-row">
                            <input type="text" id="notification-discord-webhook" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://discord.com/api/webhooks/..." value="{escape(str(discord_webhook))}">
                        </div>
                    </div>
                    <div class="notification-toggle-list">
                        {discord_toggle_rows}
                    </div>
                    <div id="notification-discord-status" class="notification-status"></div>
                    <p>{render_button("Send Discord Test", "secondary", {"onclick": "sendNotificationTest('discord')", "type": "button"})}</p>
                </div>

                <div class="notification-provider-card">
                    <h4><img src="{images.telegram}" type="image/webp" alt="Telegram logo" class="inline-icon"/> Telegram</h4>
                    <div class="input-group">
                        <label for="notification-telegram-token">Bot Token</label>
                        <div class="input-row">
                            <input type="text" id="notification-telegram-token" placeholder="123456789:..." value="{escape(str(telegram_bot_token))}">
                        </div>
                    </div>
                    <div class="input-group">
                        <label for="notification-telegram-chat-id">Chat ID</label>
                        <div class="input-row">
                            <input type="text" id="notification-telegram-chat-id" placeholder="987654321 or @channel" value="{escape(str(telegram_chat_id))}">
                        </div>
                    </div>
                    <div class="notification-toggle-list">
                        {telegram_toggle_rows}
                    </div>
                    <div id="notification-telegram-status" class="notification-status"></div>
                    <p>{render_button("Send Telegram Test", "secondary", {"onclick": "sendNotificationTest('telegram')", "type": "button"})}</p>
                </div>

                <div class="notification-provider-card">
                    <h4><img src="{images.pushover}" type="image/webp" alt="Pushover logo" class="inline-icon"/> Pushover</h4>
                    <div class="input-group">
                        <label for="notification-pushover-token">Application API Token</label>
                        <div class="input-row">
                            <input type="text" id="notification-pushover-token" placeholder="30-character application token" value="{escape(str(pushover_api_token))}">
                        </div>
                    </div>
                    <div class="input-group">
                        <label for="notification-pushover-user-key">User or Group Key</label>
                        <div class="input-row">
                            <input type="text" id="notification-pushover-user-key" placeholder="30-character user or group key" value="{escape(str(pushover_user_key))}">
                        </div>
                    </div>
                    <div class="notification-toggle-list">
                        {pushover_toggle_rows}
                    </div>
                    <div id="notification-pushover-status" class="notification-status"></div>
                    <p>{render_button("Send Pushover Test", "secondary", {"onclick": "sendNotificationTest('pushover')", "type": "button"})}</p>
                </div>

                <div id="notification-save-status" class="notification-status"></div>
                <p>{render_button("Save Notification Settings", "primary", {"onclick": "saveNotificationSettings()", "type": "button", "id": "notificationSaveBtn"})}</p>
            </div>
        </details>
    </div>

      </div>
    </div>
    <div class="section help-link">
        <a href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#instructions" target="_blank">
            Setup Instructions & Documentation
        </a>
    </div>

    <link rel="stylesheet" href="/static/settings.css">


    <script type="application/json" id="settings-config">{json_for_script(settings)}</script>
    <script src="/static/settings.js"></script>
    """
    # Add logout link for form auth
    logout_html = '<a href="/logout">Logout</a>' if show_logout_link() else ""
    return render_centered_html(info, footer_content=logout_html)
