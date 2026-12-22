"""Forms shared by the startup steps. Configuration is read by their controllers."""

from html import escape

from quasarr.providers.html_templates import (
    render_button,
    render_centered_html,
    render_form,
)
from quasarr.web.help import pyload_script_hint


def config_path_page(current_path):
    config_form_html = f'''
        <form action="/api/config" method="post" data-setup>
            <label for="config_path">Path</label>
            <input type="text" id="config_path" autocapitalize="off" autocorrect="off" spellcheck="false" name="config_path" placeholder="{escape(str(current_path))}"><br>
            {render_button("Save", "primary", {"type": "submit", "id": "submitBtn"})}
        </form>
        '''
    return render_form("Configuration folder", config_form_html)


def recovery_page(token):
    return render_form(
        "Restore your configuration",
        f"""
        <p>Quasarr cannot read the saved API key. Stop Quasarr, restore Quasarr.ini and Quasarr.db from the same backup, then restart.</p>
        <p>Only create a new key if you cannot restore the original. You will need to update connected apps and re-enter any unreadable credentials.</p>
        <form action="/regenerate-api-key" method="post" data-setup>
            <input type="hidden" name="csrf" value="{escape(token)}">
            <button type="submit" class="btn-danger">Create a new API key</button>
        </form>
        """,
    )


def downloader_page():
    return render_form(
        "Choose a downloader",
        """
        <div class="button-row">
            <a class="btn-secondary" href="/jdownloader" translate="no">JDownloader</a>
            <a class="btn-secondary" href="/haul" translate="no">Haul</a>
            <a class="btn-secondary" href="/pyload" translate="no">pyLoad</a>
        </div>
        """,
    )


def device_page():
    verify_form_html = f"""
    <span data-ui>Create an account at <a href="https://my.jdownloader.org/login.html#register" target="_blank">
    my.jdownloader.org</a></span><br>

    <p>Start JDownloader and connect it to My JDownloader.</p>

    <form id="verifyForm" action="/api/verify_jdownloader" method="post" autocomplete="off">
        <label for="user">E-Mail</label>
        <input type="text" id="user" name="user" placeholder="user@example.org" autocorrect="off"><br>
        <label for="pass">Password</label>
        <input type="password" id="pass" name="pass" placeholder="Password" autocomplete="new-password"><br>
        {
        render_button(
            "Verify Credentials",
            "secondary",
            {
                "id": "verifyButton",
                "type": "submit",
            },
        )
    }
    </form>

    <p>Quasarr applies its JDownloader settings on startup.</p>

    <form action="/api/store_jdownloader" method="post" id="deviceForm" autocomplete="off" hidden data-setup>
        <input type="hidden" id="hiddenUser" name="user">
        <input type="hidden" id="hiddenPass" name="pass">
        <label for="device">JDownloader</label>
        <select id="device" name="device" translate="no"></select><br>
        {render_button("Save", "primary", {"type": "submit", "id": "storeBtn"})}
    </form>
    <p><a href="/" data-ui>Choose a downloader</a></p>
    """

    return render_form("Sign in to My JDownloader", verify_form_html)


def haul_setup_page():
    return render_form(
        "Set up Haul",
        """
        <p>When you use Haul, Quasarr turns on automatic extraction and the deletion of extracted archives. This affects every download in that Haul instance, not only those from Quasarr.</p>
        <p>Haul needs an archive extractor. Its Docker image includes one.</p>
        <form action="/api/setup/downloader" method="post" autocomplete="off" data-setup data-retry>
            <input type="hidden" name="backend" value="haul">
            <label for="haul-url">Haul base URL</label>
            <input type="url" id="haul-url" name="url" required>
            <label for="haul-token">API token</label>
            <input type="password" id="haul-token" name="token" required autocomplete="new-password">
            <label for="haul-import-root">Import folder mapping (optional)</label>
            <input type="text" id="haul-import-root" name="import_root">
            <p>If your apps see Haul's completed folder under a different path, enter that path as the import folder mapping.</p>
            <button type="submit" class="btn-primary">Validate and use Haul</button>
        </form>
        <p><a href="/" data-ui>Choose a downloader</a></p>
        """,
    )


def pyload_setup_page():
    return render_form(
        "Set up pyLoad",
        f"""
        <p>Quasarr needs pyLoad-ng 0.5 with an API key. pyLoad 0.4 is not supported.</p>
        <p>When you use pyLoad, Quasarr turns on automatic extraction and the deletion of extracted archives. This affects every download in that pyLoad instance, not only those from Quasarr.</p>
        <p><span data-ui>Create an API key in pyLoad under</span> <code translate="no">Settings → Users → Manage API Keys</code>. <span data-ui>A user who is not an administrator needs these permissions:</span> <code translate="no">List, Add, Modify, Delete, Settings</code>.</p>
        {pyload_script_hint()}
        <form action="/api/setup/downloader" method="post" autocomplete="off" data-setup data-retry>
            <input type="hidden" name="backend" value="pyload">
            <label for="pyload-url">pyLoad base URL</label>
            <input type="url" id="pyload-url" name="url" required>
            <label for="pyload-token">API key</label>
            <input type="password" id="pyload-token" name="token" required autocomplete="new-password">
            <label for="pyload-import-root">Download folder in your apps (optional)</label>
            <input type="text" id="pyload-import-root" name="import_root">
            <p>Leave the folder empty if your apps use the same path as pyLoad.</p>
            <button type="submit" class="btn-primary">Validate and use pyLoad</button>
        </form>
        <p><a href="/" data-ui>Choose a downloader</a></p>
        """,
    )


def credentials_page(shorthand, domain):
    credentials_inputs = f"""
    <span data-ui>Create an account at <a href="https://{escape(domain)}">{escape(domain)}</a></span><br><br>
    <label for="user">Login</label>
    <input type="text" id="user" name="user" placeholder="User" autocorrect="off"><br>

    <label for="password">Password</label>
    <input type="password" id="password" name="password" placeholder="Password" autocomplete="new-password"><br>
    """

    form_html = f"""
    <form id="credentialsForm" action="/api/credentials/{escape(shorthand)}" method="post" autocomplete="off" data-setup>
        {credentials_inputs}
        <div class="button-row">
            {render_button("Save", "primary", {"type": "submit", "id": "submitBtn"})}
            <button type="button" class="btn-secondary" id="skipBtn" data-skip="Failed to skip login">Skip for now</button>
        </div>
    </form>
    <p>
        You can skip this step and sign in later. Until then, Quasarr cannot use this site.
    </p>
    """

    return render_form(shorthand, form_html)


def render_reconnect_success(message, *, detail=""):
    """Continue as soon as the next setup step is ready."""
    context = f'<p translate="no">{escape(detail)}</p>' if detail else ""
    return render_centered_html(f"""
        <h2>Success</h2>
        <p>{escape(message)}</p>{context}
        <a href="/" id="reconnectBtn">Continue</a>
    """)


def arr_client_selection_form(radarr_required_sites, sonarr_required_sites):
    radarr_sites = ", ".join(sorted(site.upper() for site in radarr_required_sites))
    sonarr_sites = ", ".join(sorted(site.upper() for site in sonarr_required_sites))
    return f"""
    <p>Your sites support both movie and TV searches. Quasarr needs one
    *arr client to launch, but does not require both.</p>
    <p>Choose the client you use. You can configure the other later in Settings.</p>
    <form action="/api/arr/client" method="post">
        <p><button class="btn-primary" type="submit" name="client" value="radarr">Use Radarr</button>
        <small>Required by: <span translate="no">{escape(radarr_sites)}</span></small></p>
        <p><button class="btn-primary" type="submit" name="client" value="sonarr">Use Sonarr</button>
        <small>Required by: <span translate="no">{escape(sonarr_sites)}</span></small></p>
    </form>
    """


def arr_settings_form(client, required_sites, current_url, current_api_key):
    instructions, port = {
        "Radarr": (
            "Enter your Radarr URL and API key so Quasarr can look up movie details.",
            7878,
        ),
        "Sonarr": (
            "Enter your Sonarr URL and API key so Quasarr can look up series details.",
            8989,
        ),
    }[client]
    site_list = ", ".join(sorted(s.upper() for s in required_sites))

    return f"""
    <p>{instructions}</p>
    <p>Required by: <span translate="no">{escape(site_list)}</span></p>

    <form action="/api/{client.lower()}/save" method="post" autocomplete="off" data-setup>
        <label for="url">{client} URL</label>
        <input type="text" id="url" name="url" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="http://192.168.0.1:{port}" value="{escape(str(current_url))}" required><br>
        <label for="api_key">{client} API Key</label>
        <input type="password" id="api_key" name="api_key" placeholder="{client} API key" value="{escape(str(current_api_key))}" autocomplete="new-password" required><br>
        <div class="button-row">
            {render_button("Save", "primary", {"type": "submit", "id": "submitBtn"})}
        </div>
    </form>
    """
