"""Persisted downloader selection and backend connection references."""

from quasarr.i18n import translate
from quasarr.providers.log import info
from quasarr.storage.config import Config

BACKENDS = {"jdownloader": "JDownloader", "haul": "Haul", "pyload": "pyLoad"}


def _has_config(shared_state):
    return bool(shared_state.values.get("configfile"))


def selected_backend(shared_state):
    """The chosen downloader, or None until the user has chosen one."""
    if not _has_config(shared_state):
        return None
    name = Config("Downloader", create=False).get("backend")
    return name if name in BACKENDS else None


def _server_config(shared_state, name, keys):
    if not _has_config(shared_state):
        return {}
    config = Config("Downloader", create=False)
    values = {
        key.removeprefix(f"{name}_"): str(value or "")
        for key, value in config.get_many([f"{name}_{key}" for key in keys]).items()
    }
    return values if any(values.values()) else {}


def haul_config(shared_state):
    return _server_config(
        shared_state, "haul", ("url", "token", "done_dir", "import_root")
    )


def pyload_config(shared_state):
    return _server_config(
        shared_state,
        "pyload",
        ("url", "token", "done_dir", "import_root"),
    )


def jd_configured(shared_state):
    if not _has_config(shared_state):
        return False
    config = Config("JDownloader", create=False)
    return all(config.get_many(("user", "password", "device")).values())


def jd_enabled(shared_state):
    # JDownloader keeps its own jobs, so a configured device stays in use while
    # another downloader is selected.
    return selected_backend(shared_state) == "jdownloader" or jd_configured(
        shared_state
    )


def downloader_configured(shared_state):
    servers = {"haul": haul_config, "pyload": pyload_config}
    if selected_backend(shared_state) in servers:
        config = servers[selected_backend(shared_state)](shared_state)
        return all(config.get(key) for key in ("url", "token", "done_dir"))
    return selected_backend(shared_state) == "jdownloader" and jd_configured(
        shared_state
    )


def log_setting(name, location, expected_value, success):
    """Tell the user which setting Quasarr changed in their downloader."""
    status = translate("Updated") if success else translate("Failed to update")
    info(
        translate(
            '{status} "{name}" in "{location}" to "{expected_value}".',
            status=status,
            name=name,
            location=location,
            expected_value=expected_value,
        )
    )


def migrate_downloader_selection(shared_state):
    """Record JDownloader for installations from before the downloader choice.

    Runs once: afterwards the selection is stored like any other.
    """
    if Config("Downloader", create=False).get("backend"):
        return False
    if not jd_configured(shared_state):
        return False
    Config("Downloader", create=False).save("backend", "jdownloader")
    return True
