"""JDownloader connection state for browser routes."""

from quasarr.downloads.backends.lifecycle import jd_health
from quasarr.storage.config import Config


def get_jdownloader_status(shared_state):
    return {
        "connected": jd_health(shared_state)["ready"],
        "device_name": Config("JDownloader", create=False).get("device") or "",
    }
