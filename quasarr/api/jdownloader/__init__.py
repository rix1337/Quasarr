"""JDownloader connection state for browser routes."""

from quasarr.storage.config import Config


def get_jdownloader_status(shared_state):
    device = shared_state.values.get("device")
    return {
        "connected": device is not None and device is not False,
        "device_name": Config("JDownloader").get("device") or "",
    }
