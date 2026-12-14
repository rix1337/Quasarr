# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from html import escape

import quasarr.providers.html_images as images
from quasarr.constants import (
    LINK_PROTECTION_NAMES,
    NOTIFICATION_PROVIDERS,
    TIMEOUT_SLOW_MODE_DEFINITIONS,
    TIMEOUT_SLOW_MODE_MULTIPLIER,
)
from quasarr.providers.html_templates import (
    render_button,
    render_centered_html,
)
from quasarr.providers.notifications.helpers.notification_types import (
    get_notification_type_label,
    get_user_configurable_notification_types,
)
from quasarr.web import icon
from quasarr.web.layout import json_for_script


def render_overview(
    *,
    pending,
    api_key,
    jd_status,
    jd_user,
    jd_pass,
    jd_device,
    requirements,
    issue_count,
    working_count,
    total_count,
    is_flaresolverr_skipped,
    flaresolverr_url,
    radarr_url,
    radarr_api_key,
    sonarr_url,
    sonarr_api_key,
    notification_settings,
    timeout_slow_mode_settings,
    crypters_enabled,
    internal_address,
    logout,
):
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

    device = escape(jd_status["device_name"])
    connection = "connected" if jd_status["connected"] else "disconnected"
    status_bars = f"""
        <dl class="service-health">
            <div class="{"success" if jd_status["connected"] else "error"}">
                <dt translate="no">JDownloader</dt>
                <dd><span translate="no">{device}</span> <span data-ui>{connection}</span></dd>
            </div>
            <div id="site-health" class="{hostname_status_class}">
                <dt><a href="/hostnames">Sites</a></dt>
                <dd data-ui>{hostname_status_text}</dd>
            </div>
        </dl>
    """

    flaresolverr_warning = ""
    if is_flaresolverr_skipped:
        flaresolverr_warning = """
        <div class="alert alert-warning">
            <span>flaresolverr-next setup was skipped. Some sites may not work.</span>
        </div>
        """

    notification_cases = [
        (
            notification_type.value,
            get_notification_type_label(notification_type),
        )
        for notification_type in get_user_configurable_notification_types()
    ]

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
        "requirements": requirements,
        "issue_count": issue_count,
        "notification_cases": notification_cases_data,
        "timeout_slow_mode_keys": timeout_slow_mode_keys_data,
        "timeout_slow_mode_definitions": timeout_slow_mode_definitions_data,
        "notification_providers": notification_providers_data,
        "link_protection_keys": link_protection_keys_data,
    }
    info = f"""
    <h2 class="overview">Overview</h2>
    <a id="captcha-action" href="/captcha" {"hidden" if not pending else ""}>
        {icon("captcha")}<strong data-ui>CAPTCHA required</strong>
        <span class="captcha-count">{pending}</span><span data-ui>Solve now</span>
    </a>
    <section class="setup-alert" id="site-requirements" aria-live="polite" hidden></section>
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
                <p class="api-hint">In Radarr or Sonarr, use these settings for both the Newznab indexer and the SABnzbd download client.</p>

                <div class="input-group">
                    <label>URL</label>
                    <div class="input-row">
                        <input id="urlInput" type="text" readonly value="{escape(str(internal_address))}" />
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

                <p class="settings-action">
                    <button type="button" class="btn-secondary" id="confirmRegenerateApiKey">Regenerate API Key</button>
                </p>

                <div class="timeout-slow-mode-section">
                    <label class="timeout-slow-mode-heading">Timeouts</label>
                    <p class="api-hint">
                        Slow mode gives a site more time to respond. Manual searches may take longer.
                    </p>
                    <div class="notification-toggle-list">
                        {timeout_slow_mode_rows}
                    </div>
                    <div id="timeout-slow-mode-status" class="settings-status" role="status"></div>
                    <p class="timeout-slow-mode-actions"><button type="button" class="btn-primary" id="timeoutSlowModeSaveBtn">Save Timeout Settings</button></p>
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
                    <div id="jd-status" class="settings-status" role="status"></div>
                    <p><button type="button" class="btn-primary" id="verifyJDCredentials">Verify Credentials</button></p>
                </div>

                <div id="jd-device-section" hidden>
                    <input type="hidden" id="jd-current-device" value="{escape(str(jd_device))}">
                    <div class="input-group">
                        <label>Select Instance</label>
                        <div class="input-row">
                            <select id="jd-device-select" translate="no"></select>
                        </div>
                    </div>
                    <div id="jd-save-status" class="settings-status" role="status"></div>
                    <p><button type="button" class="btn-primary" id="saveJDSettings">Save</button></p>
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

                <form action="/api/flaresolverr" method="post" data-setup>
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
                    Use Radarr for movies and Sonarr for TV shows. For a site that supports both, either app is enough.
                </p>

                <div class="notification-provider-card">
                    <h4>Radarr</h4>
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
                    <div id="radarr-save-status" class="settings-status" role="status"></div>
                    <p>
                        <button type="button" class="btn-primary" id="radarrSaveBtn">Save Radarr Settings</button>
                        <button type="button" class="btn-secondary" id="radarrClearBtn">Clear</button>
                    </p>
                </div>

                <div class="notification-provider-card">
                    <h4>Sonarr</h4>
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
                    <div id="sonarr-save-status" class="settings-status" role="status"></div>
                    <p>
                        <button type="button" class="btn-primary" id="sonarrSaveBtn">Save Sonarr Settings</button>
                        <button type="button" class="btn-secondary" id="sonarrClearBtn">Clear</button>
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
                    If you disable a crypter, your apps can try another release when all links use that crypter. Packages already waiting for a CAPTCHA stay in the queue.
                </p>
                <div id="crypter-status" class="settings-status" role="status"></div>
                <p><button type="button" class="btn-primary" id="crypterSaveBtn">Save Kill Switches</button></p>
            </div>
        </details>
    </div>

    <div class="section">
        <details id="notificationsDetails">
            <summary id="notificationsSummary">{icon("notifications")}<span data-ui>Notifications</span></summary>
            <div class="api-settings">
                <p class="api-hint">
                    Choose where to receive notifications.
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
                    <div id="notification-discord-status" class="settings-status" role="status"></div>
                    <p>{render_button("Send Discord Test", "secondary", {"data-test-provider": "discord", "type": "button"})}</p>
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
                    <div id="notification-telegram-status" class="settings-status" role="status"></div>
                    <p>{render_button("Send Telegram Test", "secondary", {"data-test-provider": "telegram", "type": "button"})}</p>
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
                    <div id="notification-pushover-status" class="settings-status" role="status"></div>
                    <p>{render_button("Send Pushover Test", "secondary", {"data-test-provider": "pushover", "type": "button"})}</p>
                </div>

                <div id="notification-save-status" class="settings-status" role="status"></div>
                <p><button type="button" class="btn-primary" id="notificationSaveBtn">Save Notification Settings</button></p>
            </div>
        </details>
    </div>

      </div>
    </div>
    <div class="section help-link">
        <a href="https://github.com/rix1337/Quasarr?tab=readme-ov-file#getting-started" target="_blank" rel="noopener noreferrer">
            Setup Instructions & Documentation
        </a>
    </div>

    <link rel="stylesheet" href="/static/settings.css">


    <script type="application/json" id="settings-config">{json_for_script(settings)}</script>
    <script src="/static/site-requirements.js"></script>
    <script src="/static/settings.js"></script>
    """
    # Add logout link for form auth
    logout_html = '<a href="/logout">Logout</a>' if logout else ""
    return render_centered_html(info, footer_content=logout_html)
