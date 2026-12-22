"""The downloader in use and its connection reference."""

from quasarr.storage.config import Config

BACKENDS = {"jdownloader": "JDownloader"}


def _has_config(shared_state):
    return bool(shared_state.values.get("configfile"))


def selected_backend(shared_state):
    return "jdownloader" if _has_config(shared_state) else None


def jd_configured(shared_state):
    if not _has_config(shared_state):
        return False
    config = Config("JDownloader", create=False)
    return all(config.get_many(("user", "password", "device")).values())


def jd_enabled(shared_state):
    return selected_backend(shared_state) == "jdownloader"
