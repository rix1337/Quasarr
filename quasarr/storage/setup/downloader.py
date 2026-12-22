"""Validate and save downloader selection through the existing setup surfaces."""

from bottle import Bottle, request, response

from quasarr.downloads.backends.config import (
    haul_config,
    jd_configured,
    selected_backend,
)
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.downloads.backends.lifecycle import (
    haul_health,
    haul_status_fields,
    jd_health,
)
from quasarr.i18n import translate
from quasarr.providers import web_server
from quasarr.providers.html_templates import render_fail
from quasarr.providers.log import info
from quasarr.storage.config import Config
from quasarr.storage.setup.common import add_no_cache_headers, setup_auth
from quasarr.storage.setup.jdownloader import (
    save_jdownloader_settings,
    verify_jdownloader_credentials,
)
from quasarr.web.setup import (
    device_page,
    downloader_page,
    haul_setup_page,
    render_reconnect_success,
)


def downloader_status(shared_state):
    from quasarr.downloads.backends.haul import has_jobs

    selected = selected_backend(shared_state)
    status = {"selected": selected, "backends": {}}
    if selected == "jdownloader" or jd_configured(shared_state):
        status["backends"]["jdownloader"] = jd_health(shared_state)
    if selected == "haul" or has_jobs(shared_state):
        status["backends"]["haul"] = haul_health(shared_state)
    return status


def _failure(message, is_setup, status=400, health=None):
    response.status = status
    if is_setup:
        return render_fail(message)
    response.content_type = "application/json"
    result = {"success": False, "message": message}
    if health is not None:
        result["health"] = health
    return result


def save_downloader_settings(shared_state, *, is_setup=False):
    from quasarr.downloads.backends.haul import (
        drop_removals,
        has_jobs,
        holds_server,
        validate_config,
    )
    from quasarr.downloads.backends.locations import normalize_root, normalize_url

    raw = (
        request.json
        if request.content_type.startswith("application/json")
        else request.forms
    )
    data = raw if hasattr(raw, "get") else {}
    name = data.get("backend")
    selected = selected_backend(shared_state)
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

    if name != "haul":
        return _failure("Select a supported downloader", is_setup)

    activate = is_setup or data.get("activate") is not False
    saved = haul_config(shared_state)

    def form_value(key):
        if request.content_type.startswith("application/json"):
            value = data.get(key, "")
        else:
            value = data.getunicode(key, "")
        return value.strip() if isinstance(value, str) else ""

    url = normalize_url(form_value("url"))
    token = form_value("token")
    mapping = form_value("import_root")
    candidate = {
        "url": url,
        "token": token or (saved.get("token", "") if url == saved.get("url") else ""),
        "import_root": normalize_root(mapping) if mapping else "",
    }
    if mapping and not candidate["import_root"]:
        return _failure("Provide an absolute Haul import folder", is_setup)
    if any(saved.get(key, "") != candidate[key] for key in ("url", "import_root")):
        if holds_server(shared_state):
            return _failure(
                "Haul still owns jobs. Keep its address and folder mapping until they finish and are removed.",
                is_setup,
                409,
            )
    if not token and url != saved.get("url"):
        return _failure("Enter the API token for this Haul address", is_setup)
    try:
        health = validate_config(candidate, configure=True)
    except Exception:
        return _failure("Could not check the Haul connection", is_setup, 502)
    if not health["ready"]:
        return _failure(
            health["reason"],
            is_setup,
            400 if health["reachable"] or not health["configured"] else 502,
            haul_status_fields(health, candidate),
        )
    candidate["done_dir"] = health["done_dir"]
    with selection_lock:
        if saved != haul_config(shared_state) or selected != selected_backend(
            shared_state
        ):
            return _failure(
                "Downloader settings changed. Reload and retry.", is_setup, 409
            )
        moved = has_jobs(shared_state) and any(
            saved.get(key) != candidate[key]
            for key in ("url", "done_dir", "import_root")
        )
        if moved and holds_server(shared_state):
            return _failure(
                "Haul still owns jobs. Keep its address and folder mapping until they finish and are removed.",
                is_setup,
                409,
            )
        updates = {"haul_" + key: value for key, value in candidate.items()}
        if activate:
            updates["backend"] = name
        Config("Downloader", create=False).save_many(updates)
        if moved:
            drop_removals(shared_state)
        shared_state.update("haul_health", haul_status_fields(health, candidate))

    if is_setup:
        web_server.finish_setup_step()
        return render_reconnect_success("Haul is ready")
    return {"success": True, "backend": name if activate else selected}


def downloader_config(shared_state):
    """Serve the required downloader step with either backend available."""
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    app.get("/", callback=downloader_page)
    app.get("/jdownloader", callback=device_page)
    app.get("/haul", callback=haul_setup_page)

    @app.post("/api/setup/downloader")
    def store_haul():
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
