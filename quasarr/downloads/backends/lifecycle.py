"""Backend workers and their redacted status for the API process."""

import os
import sys
import time

from quasarr.downloads.backends import jd_connection
from quasarr.downloads.backends.config import (
    haul_config,
    jd_configured,
    jd_enabled,
    pyload_config,
    selected_backend,
)
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.i18n import LogMessage, translate
from quasarr.providers import shared_state
from quasarr.providers.log import configure_error_log, crit, error, info, warn

HEALTH_INTERVAL = 30
# pyLoad allows 100 requests per minute, and one check takes nine.
PYLOAD_HEALTH_INTERVAL = 60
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


def _server_health(state, key, config, checking, missing):
    cached = state.values.get(key)
    if isinstance(cached, dict):
        return {
            key: cached[key] for key in ("configured", "reachable", "ready", "reason")
        }
    return {
        "configured": bool(config),
        "reachable": False,
        "ready": False,
        "reason": checking if config else missing,
    }


def haul_health(state):
    return _server_health(
        state,
        "haul_health",
        haul_config(state),
        LogMessage("Checking Haul connection"),
        LogMessage("Haul is not configured"),
    )


def pyload_health(state):
    return _server_health(
        state,
        "pyload_health",
        pyload_config(state),
        LogMessage("Checking pyLoad connection"),
        LogMessage("pyLoad is not configured"),
    )


def _watch_server(name, key, module, read_config, failed, status_fields, log, interval):
    """Keep the health of one server current while it is selected or holds jobs."""
    logged = None
    configured = False
    while True:
        config = read_config(shared_state)
        selected = selected_backend(shared_state) == name
        ready = False
        if config and (selected or module.has_jobs(shared_state)):
            try:
                health = module.validate_config(
                    config, configure=selected and not configured
                )
            except Exception:
                health = {
                    "configured": True,
                    "reachable": False,
                    "ready": False,
                    "reason": failed,
                }
            health = status_fields(health, config)
            with selection_lock:
                if config == read_config(shared_state):
                    shared_state.update(key, health)
            if logged != (health["ready"], health["reason"]):
                log(health)
            logged = (health["ready"], health["reason"])
            ready = health["ready"]
            configured = selected and ready
        time.sleep(interval if ready else HEALTH_INTERVAL)


def haul_connection(shared_state_dict, shared_state_lock):
    from quasarr.downloads.backends import haul

    shared_state.set_state(shared_state_dict, shared_state_lock)
    configure_error_log(os.path.dirname(shared_state.values["configfile"]))
    try:
        _watch_server(
            "haul",
            "haul_health",
            haul,
            haul_config,
            LogMessage("Could not check the Haul connection"),
            haul_status_fields,
            _log_haul_health,
            HEALTH_INTERVAL,
        )
    except KeyboardInterrupt:
        pass


def pyload_connection(shared_state_dict, shared_state_lock):
    from quasarr.downloads.backends import pyload

    shared_state.set_state(shared_state_dict, shared_state_lock)
    configure_error_log(os.path.dirname(shared_state.values["configfile"]))
    try:
        _watch_server(
            "pyload",
            "pyload_health",
            pyload,
            pyload_config,
            LogMessage("Could not check the pyLoad connection"),
            server_status_fields,
            _log_pyload_health,
            PYLOAD_HEALTH_INTERVAL,
        )
    except KeyboardInterrupt:
        pass


def _log_haul_health(health):
    if health["ready"]:
        info(translate("Connection to Haul successful"))
    else:
        warn(
            translate("Haul is not ready: {reason}", reason=health["reason"].localized)
        )


def _log_pyload_health(health):
    if health["ready"]:
        info(translate("Connection to pyLoad successful"))
    else:
        warn(
            translate(
                "pyLoad is not ready: {reason}", reason=health["reason"].localized
            )
        )


def server_status_fields(health, config=None):
    return {
        "configured": bool(health["configured"]),
        "reachable": bool(health["reachable"]),
        "ready": bool(health["ready"]),
        "reason": health["reason"],
    }


def haul_status_fields(health, config):
    fields = server_status_fields(health)
    if (
        fields["ready"]
        and config.get("done_dir")
        and health.get("done_dir") != config["done_dir"]
    ):
        fields["ready"] = False
        fields["reason"] = LogMessage(
            "Haul completed folder differs from the saved configuration"
        )
    return fields


def _maintain_jd():
    if selected_backend(shared_state) == "jdownloader":
        try:
            jd_connection.set_device_settings()
        except Exception as e:
            error(translate("Error checking settings: {e}", e=e))

    if selected_backend(shared_state) == "jdownloader":
        try:
            jd_connection.update_jdownloader()
        except Exception as e:
            error(translate("Error updating JDownloader: {e}", e=e))

    if selected_backend(shared_state) == "jdownloader":
        try:
            jd_connection.start_downloads()
        except Exception as e:
            error(translate("Error starting downloads: {e}", e=e))


def _jd_check_interval(selected):
    from quasarr.downloads.backends import mixed_mode

    # Next to another downloader no request reconnects JDownloader, only this worker.
    if selected and not mixed_mode(shared_state):
        return JD_CHECK_INTERVAL
    return HEALTH_INTERVAL


def jdownloader_connection(shared_state_dict, shared_state_lock):
    try:
        shared_state.set_state(shared_state_dict, shared_state_lock)
        configure_error_log(os.path.dirname(shared_state.values["configfile"]))

        while True:
            if not jd_enabled(shared_state):
                # A reconnect may still have finished after it was disconnected.
                if shared_state.values.get("device"):
                    shared_state.update("device", False)
                time.sleep(HEALTH_INTERVAL)
                continue

            jd_connection.set_device_from_config()
            device = jd_connection.get_device(lambda: jd_enabled(shared_state))
            if device is None:
                continue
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

            maintained = False
            while jd_enabled(shared_state):
                selected = selected_backend(shared_state) == "jdownloader"
                if selected and not maintained:
                    _maintain_jd()
                maintained = selected
                time.sleep(_jd_check_interval(selected))
                if not jd_connection.check_device(shared_state.values.get("device")):
                    warn(translate("Lost connection to JDownloader. Reconnecting..."))
                    shared_state.update("device", False)
                    break
    except KeyboardInterrupt:
        pass
