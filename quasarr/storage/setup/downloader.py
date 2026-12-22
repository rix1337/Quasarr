"""Validate and save downloader selection through the existing setup surfaces."""

from bottle import Bottle, request, response

from quasarr.downloads.backends.config import (
    haul_config,
    jd_configured,
    pyload_config,
    selected_backend,
)
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.downloads.backends.lifecycle import (
    haul_health,
    haul_status_fields,
    jd_health,
    pyload_health,
    server_status_fields,
)
from quasarr.i18n import translate
from quasarr.providers import web_server
from quasarr.providers.html_templates import render_form
from quasarr.providers.log import info
from quasarr.storage.config import Config
from quasarr.storage.setup.common import add_no_cache_headers, setup_auth
from quasarr.storage.setup.jdownloader import (
    save_jdownloader_settings,
    verify_jdownloader_credentials,
)
from quasarr.web.help import render_pyload_script
from quasarr.web.setup import (
    device_page,
    downloader_page,
    haul_setup_page,
    pyload_setup_page,
    render_reconnect_success,
)


def downloader_status(shared_state):
    from quasarr.downloads.backends import haul, pyload

    selected = selected_backend(shared_state)
    status = {"selected": selected, "backends": {}}
    if selected == "jdownloader" or jd_configured(shared_state):
        status["backends"]["jdownloader"] = jd_health(shared_state)
    for name, module, health in (
        ("haul", haul, haul_health),
        ("pyload", pyload, pyload_health),
    ):
        if selected == name or module.has_jobs(shared_state):
            status["backends"][name] = health(shared_state)
    return status


def _json_request():
    return request.content_type.startswith("application/json")


def _failure(message, is_setup, status=400, health=None):
    response.status = status
    if is_setup and not _json_request():
        # Without the setup script, return to the form instead of the selection.
        name = request.forms.get("backend")
        path = f"/{name}" if name in ("haul", "pyload") else "/"
        return render_form(message, f'<a href="{path}">Back</a>')
    response.content_type = "application/json"
    result = {"success": False, "message": message}
    if health is not None:
        result["health"] = health
    return result


def _form_value(data, key):
    if _json_request():
        value = data.get(key, "")
    else:
        value = data.getunicode(key, "")
    return value.strip() if isinstance(value, str) else ""


def save_downloader_settings(shared_state, *, is_setup=False):
    raw = request.json if _json_request() else request.forms
    data = raw if hasattr(raw, "get") else {}
    name = data.get("backend")
    if name == "jdownloader" and not is_setup:
        if not jd_configured(shared_state):
            return _failure("Configure a JDownloader device first", is_setup)
        config = Config("JDownloader", create=False)
        settings = config.get_many(("user", "password", "device"))
        if not shared_state.set_device(*settings.values()):
            return _failure("Could not connect to selected device", is_setup)
        with selection_lock:
            Config("Downloader", create=False).save("backend", name)
        return {"success": True, "backend": name}
    if name in ("haul", "pyload"):
        return _save_server(shared_state, name, data, is_setup)
    return _failure("Select a supported downloader", is_setup)


def _save_server(shared_state, name, data, is_setup):
    """Validate and save a downloader that Quasarr reaches by address and key."""
    from quasarr.downloads.backends import haul, pyload
    from quasarr.downloads.backends.locations import normalize_root, normalize_url

    is_haul = name == "haul"
    module = haul if is_haul else pyload
    read_config = haul_config if is_haul else pyload_config
    status_fields = haul_status_fields if is_haul else server_status_fields

    def still_owns_jobs():
        return _failure(
            "Haul still owns jobs. Keep its address and folder mapping until they finish and are removed."
            if is_haul
            else "pyLoad still owns jobs. Keep its address and folder until they finish and are removed.",
            is_setup,
            409,
        )

    activate = is_setup or data.get("activate") is not False
    selected = selected_backend(shared_state)
    saved = read_config(shared_state)
    url = normalize_url(_form_value(data, "url"))
    token = _form_value(data, "token")
    candidate = {
        "url": url,
        "token": token or (saved.get("token", "") if url == saved.get("url") else ""),
    }
    folder = _form_value(data, "import_root")
    candidate["import_root"] = normalize_root(folder) if folder else ""
    if folder and not candidate["import_root"]:
        return _failure(
            "Provide an absolute Haul import folder"
            if is_haul
            else "The pyLoad folder path must be absolute.",
            is_setup,
        )
    if any(saved.get(key, "") != candidate[key] for key in ("url", "import_root")):
        if module.holds_server(shared_state):
            return still_owns_jobs()
    if not token and url != saved.get("url"):
        return _failure(
            "Enter the API token for this Haul address"
            if is_haul
            else "Enter the API key for this pyLoad address",
            is_setup,
        )
    try:
        health = module.validate_config(
            candidate, configure=activate or selected == name
        )
    except Exception:
        return _failure(
            "Could not check the Haul connection"
            if is_haul
            else "Could not check the pyLoad connection",
            is_setup,
            502,
        )
    if not health["ready"]:
        return _failure(
            health["reason"],
            is_setup,
            400 if health["reachable"] or not health["configured"] else 502,
            status_fields(health, candidate),
        )
    candidate["done_dir"] = health["done_dir"]
    with selection_lock:
        if saved != read_config(shared_state) or selected != selected_backend(
            shared_state
        ):
            return _failure(
                "Downloader settings changed. Reload and retry.", is_setup, 409
            )
        moved = module.has_jobs(shared_state) and any(
            saved.get(key) != candidate[key]
            for key in ("url", "done_dir", "import_root")
        )
        if moved and module.holds_server(shared_state):
            return still_owns_jobs()
        updates = {f"{name}_{key}": value for key, value in candidate.items()}
        if activate:
            updates["backend"] = name
        Config("Downloader", create=False).save_many(updates)
        if moved:
            module.drop_removals(shared_state)
        shared_state.update(f"{name}_health", status_fields(health, candidate))

    if is_setup:
        web_server.finish_setup_step()
        if not _json_request():
            return render_reconnect_success(
                "Haul is ready" if is_haul else "pyLoad is ready"
            )
    return {"success": True, "backend": name if activate else selected}


def downloader_config(shared_state):
    """Serve the required downloader step with every backend available."""
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    app.get("/", callback=downloader_page)
    app.get("/jdownloader", callback=device_page)
    app.get("/haul", callback=haul_setup_page)
    app.get("/pyload", callback=pyload_setup_page)
    # The pyLoad form links to its script there.
    app.get("/help", callback=render_pyload_script)

    @app.post("/api/setup/downloader")
    def store_server():
        return save_downloader_settings(shared_state, is_setup=True)

    @app.post("/api/verify_jdownloader")
    def verify_jdownloader():
        return verify_jdownloader_credentials(shared_state)

    @app.post("/api/store_jdownloader")
    def store_jdownloader():
        return save_jdownloader_settings(shared_state, is_setup=True)

    info(
        translate(
            'Downloader setup required. Starting setup at: "{external_address}".',
            external_address=shared_state.values["external_address"],
        )
    )
    return web_server.serve_setup(app)
