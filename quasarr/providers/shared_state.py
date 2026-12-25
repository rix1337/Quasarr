# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import os
from urllib import parse

from quasarr.constants import (
    LINK_PROTECTION_NAMES,
    SHARE_HOSTERS_LOWERCASE,
)
from quasarr.downloads.backends.jd_connection import (
    connection_lost as connection_lost,
)
from quasarr.downloads.backends.jd_connection import get_device as get_device
from quasarr.downloads.backends.jd_connection import get_devices as get_devices
from quasarr.downloads.backends.jd_connection import (
    reconnect_without_waiting as reconnect_without_waiting,
)
from quasarr.downloads.backends.jd_connection import (
    run_device_request as run_device_request,
)
from quasarr.downloads.backends.jd_connection import set_device as set_device
from quasarr.i18n import LogMessage, translate
from quasarr.providers.log import debug, info
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

values = {}
lock = None


def set_state(manager_dict, manager_lock):
    global values
    global lock
    values = manager_dict
    lock = manager_lock


def update(key, value):
    global values
    global lock
    lock.acquire()
    try:
        values[key] = value
    finally:
        lock.release()


def set_connection_info(internal_address, external_address, port):
    internal_address = internal_address.strip().rstrip("/")
    external_address = external_address.strip().rstrip("/")
    if internal_address.count(":") < 2:
        internal_address = f"{internal_address}:{port}"
    update("internal_address", internal_address)
    update("external_address", external_address)
    update("port", port)


def set_files(config_path):
    update("configfile", os.path.join(config_path, "Quasarr.ini"))
    update("dbfile", os.path.join(config_path, "Quasarr.db"))


def generate_api_key():
    api_key = os.urandom(32).hex()
    Config("API").save("key", api_key)
    info(
        translate(
            "Generated a new API key. You can find it under Settings in the web UI."
        )
    )
    return api_key


def extract_valid_hostname(url, shorthand):
    error = None
    try:
        if "://" not in url:
            url = "http://" + url
        result = parse.urlparse(url)
        domain = result.netloc
        parts = domain.split(".")

        if domain.startswith(".") or domain.endswith(".") or "." not in domain[1:-1]:
            message = LogMessage(
                'Error: "{domain}" must contain a "." somewhere in the middle – you need to provide a full domain name!',
                domain=domain,
            )
            domain = None
            error = (
                'Provide a full domain name ("{domain}" has no dot in the middle)',
                {"domain": result.netloc},
            )

        elif any(name in parts for name in LINK_PROTECTION_NAMES):
            offending = next(part for part in parts if part in LINK_PROTECTION_NAMES)
            message = LogMessage(
                'Error: "{domain}" is a link protection service ({link_protection_names}) and cannot be used as a hostname. Provide the site that links to it instead.',
                domain=domain,
                link_protection_names=LINK_PROTECTION_NAMES[offending],
            )
            error = (
                '"{domain}" is a link protection service ({service}); provide the site that links to it instead',
                {"domain": domain, "service": LINK_PROTECTION_NAMES[offending]},
            )
            domain = None

        elif any(hoster in parts for hoster in SHARE_HOSTERS_LOWERCASE):
            offending = next(host for host in parts if host in SHARE_HOSTERS_LOWERCASE)
            message = LogMessage(
                'Error: "{domain}" is a file‑hosting domain and cannot be used here directly! Instead please provide a valid hostname that serves direct file links (including "{offending}").',
                domain=domain,
                offending=offending,
            )
            error = (
                '"{domain}" is a file hosting domain; provide a site that serves direct file links',
                {"domain": domain},
            )
            domain = None

        elif all(char in domain for char in shorthand):
            message = LogMessage(
                '"{domain}" contains both characters from shorthand "{shorthand}". Continuing...',
                domain=domain,
                shorthand=shorthand,
            )

        else:
            message = LogMessage(
                'Error: "{domain}" does not contain both characters from shorthand "{shorthand}".',
                domain=domain,
                shorthand=shorthand,
            )
            error = (
                '"{domain}" does not contain both letters of "{shorthand}"',
                {"domain": domain, "shorthand": shorthand},
            )
            domain = None
    except Exception as e:
        message = LogMessage("Error: {e}. Please provide a valid URL.", e=e)
        error = ("Not a valid address", {})
        domain = None

    debug(message.localized)
    return {
        "domain": domain,
        "message": str(message),
        "error": error[0] if error else "",
        "error_args": error[1] if error else {},
    }


def get_db(table):
    return DataBase(table)
