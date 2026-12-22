"""Backend workers and their redacted status for the API process."""

import os
import sys
import time

from quasarr.downloads.backends import jd_connection
from quasarr.downloads.backends.config import jd_configured
from quasarr.i18n import LogMessage, translate
from quasarr.providers import shared_state
from quasarr.providers.log import configure_error_log, crit, error, info, warn

JD_CHECK_INTERVAL = 300


def jd_health(state):
    device = state.values.get("device")
    connected = (
        device is not None and device is not False and not isinstance(device, str)
    )
    configured = connected or jd_configured(state)
    return {
        "configured": configured,
        "reachable": connected,
        "ready": connected,
        "reason": ""
        if connected
        else LogMessage("Not connected")
        if configured
        else LogMessage("Not set up"),
    }


def _maintain_jd():
    try:
        jd_connection.set_device_settings()
    except Exception as e:
        error(translate("Error checking settings: {e}", e=e))

    try:
        jd_connection.update_jdownloader()
    except Exception as e:
        error(translate("Error updating JDownloader: {e}", e=e))

    try:
        jd_connection.start_downloads()
    except Exception as e:
        error(translate("Error starting downloads: {e}", e=e))


def jdownloader_connection(shared_state_dict, shared_state_lock):
    try:
        shared_state.set_state(shared_state_dict, shared_state_lock)
        configure_error_log(os.path.dirname(shared_state.values["configfile"]))

        while True:
            jd_connection.set_device_from_config()
            device = jd_connection.get_device()
            try:
                info(
                    translate(
                        "Connection to JDownloader successful: <g>{name}</g>",
                        name=device.name,
                    )
                )
            except Exception as e:
                crit(
                    translate(
                        "Error connecting to JDownloader: {e}! Stopping Quasarr...", e=e
                    )
                )
                sys.exit(1)

            _maintain_jd()

            while True:
                time.sleep(JD_CHECK_INTERVAL)
                if not jd_connection.check_device(shared_state.values.get("device")):
                    warn(translate("Lost connection to JDownloader. Reconnecting..."))
                    shared_state.update("device", False)
                    break
    except KeyboardInterrupt:
        pass
