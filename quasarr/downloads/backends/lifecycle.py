"""Backend workers and their redacted status for the API process."""

import os
import sys
import time

from quasarr.downloads.backends import jd_connection
from quasarr.downloads.backends.config import (
    haul_config,
    jd_configured,
    jd_enabled,
    selected_backend,
)
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.i18n import LogMessage, translate
from quasarr.providers import shared_state
from quasarr.providers.log import configure_error_log, crit, error, info, warn

HEALTH_INTERVAL = 30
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


def haul_health(state):
    cached = state.values.get("haul_health")
    if isinstance(cached, dict):
        return {
            key: cached[key] for key in ("configured", "reachable", "ready", "reason")
        }
    configured = bool(haul_config(state))
    return {
        "configured": configured,
        "reachable": False,
        "ready": False,
        "reason": LogMessage("Checking Haul connection")
        if configured
        else LogMessage("Haul is not configured"),
    }


def haul_connection(shared_state_dict, shared_state_lock):
    from quasarr.downloads.backends.haul import has_jobs, validate_config

    shared_state.set_state(shared_state_dict, shared_state_lock)
    configure_error_log(os.path.dirname(shared_state.values["configfile"]))
    logged = None
    configured = False
    try:
        while True:
            config = haul_config(shared_state)
            selected = selected_backend(shared_state) == "haul"
            if config and (selected or has_jobs(shared_state)):
                try:
                    health = validate_config(
                        config, configure=selected and not configured
                    )
                except Exception:
                    health = {
                        "configured": True,
                        "reachable": False,
                        "ready": False,
                        "reason": LogMessage("Could not check the Haul connection"),
                    }
                health = haul_status_fields(health, config)
                with selection_lock:
                    if config == haul_config(shared_state):
                        shared_state.update("haul_health", health)
                if logged != (health["ready"], health["reason"]):
                    _log_haul_health(health)
                logged = (health["ready"], health["reason"])
                configured = selected and health["ready"]
            time.sleep(HEALTH_INTERVAL)
    except KeyboardInterrupt:
        pass


def _log_haul_health(health):
    if health["ready"]:
        info(translate("Connection to Haul successful"))
    else:
        warn(
            translate("Haul is not ready: {reason}", reason=health["reason"].localized)
        )


def haul_status_fields(health, config):
    ready = bool(health["ready"])
    reason = health["reason"]
    if (
        ready
        and config.get("done_dir")
        and health.get("done_dir") != config["done_dir"]
    ):
        ready = False
        reason = LogMessage(
            "Haul completed folder differs from the saved configuration"
        )
    return {
        "configured": bool(health["configured"]),
        "reachable": bool(health["reachable"]),
        "ready": ready,
        "reason": reason,
    }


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


def jdownloader_connection(shared_state_dict, shared_state_lock):
    try:
        shared_state.set_state(shared_state_dict, shared_state_lock)
        configure_error_log(os.path.dirname(shared_state.values["configfile"]))

        while True:
            if not jd_enabled(shared_state):
                time.sleep(HEALTH_INTERVAL)
                continue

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

            maintained = False
            while jd_enabled(shared_state):
                selected = selected_backend(shared_state) == "jdownloader"
                if selected and not maintained:
                    _maintain_jd()
                maintained = selected
                time.sleep(JD_CHECK_INTERVAL if selected else HEALTH_INTERVAL)
                if not jd_connection.check_device(shared_state.values.get("device")):
                    warn(translate("Lost connection to JDownloader. Reconnecting..."))
                    shared_state.update("device", False)
                    break
    except KeyboardInterrupt:
        pass
