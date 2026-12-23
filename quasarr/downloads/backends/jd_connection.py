"""MyJDownloader transport, reconnect policy and device maintenance."""

import json
import threading
import time
from contextlib import contextmanager

from quasarr.downloads.backends.config import log_setting
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.log import error, info, warn
from quasarr.providers.myjd_api import (
    Jddevice,
    Myjdapi,
    MYJDException,
    RequestTimeoutException,
    TokenExpiredException,
)


def connect_to_jd(jd, user, password, device_name):
    try:
        jd.connect(user, password)
        jd.update_devices()
        device = jd.get_device(device_name)
    except (TokenExpiredException, RequestTimeoutException, MYJDException) as e:
        info(
            translate("Error connecting to JDownloader: {error}", error=str(e).strip())
        )
        return False
    if not device or not isinstance(device, (type, Jddevice)):
        info(
            translate(
                'Device "{device_name}" not found. Available devices may differ or be offline.',
                device_name=device_name,
            )
        )
        return False
    else:
        device.downloadcontroller.get_current_state()  # request forces direct_connection info update
        connection_info = device.check_direct_connection()
        if connection_info["status"]:
            info(
                translate(
                    "Direct connection to JDownloader established: <g>{ip}</g>",
                    ip=connection_info["ip"],
                )
            )
        else:
            info(translate("Could not establish direct connection to JDownloader."))
        shared_state.update("device", device)
        return True


def set_device(user, password, device):
    jd = Myjdapi()
    jd.set_app_key("Quasarr")
    return connect_to_jd(jd, user, password, device)


def set_device_from_config():
    from quasarr.storage.config import Config

    config = Config("JDownloader")
    user = str(config.get("user"))
    password = str(config.get("password"))
    device = str(config.get("device"))

    shared_state.update("device", False)

    if user and password and device:
        jd = Myjdapi()
        jd.set_app_key("Quasarr")
        return connect_to_jd(jd, user, password, device)
    return False


def check_device(device):
    try:
        if not isinstance(device, (type, Jddevice)):
            return False

        # Trigger a network request to verify connectivity
        # get_current_state() performs an API call to JDownloader
        state = device.downloadcontroller.get_current_state()

        if state:
            return True
        return False
    except Exception:
        return False


def connect_device():
    from quasarr.storage.config import Config

    config = Config("JDownloader")
    user = str(config.get("user"))
    password = str(config.get("password"))
    device = str(config.get("device"))

    jd = Myjdapi()
    jd.set_app_key("Quasarr")

    if user and password and device:
        try:
            jd.connect(user, password)
            jd.update_devices()
            device = jd.get_device(device)
        except (TokenExpiredException, RequestTimeoutException, MYJDException):
            pass

    if check_device(device):
        shared_state.update("device", device)
        return True
    else:
        return False


_reconnect = threading.local()
# Seconds until a waiting request notices that it is no longer wanted
WANTED_CHECK_INTERVAL = 3


@contextmanager
def reconnect_without_waiting():
    """In this thread, a lost JDownloader connection raises instead of
    waiting in the reconnect loop of get_device()."""
    previous = (
        getattr(_reconnect, "fail_fast", False),
        getattr(_reconnect, "lost", False),
    )
    _reconnect.fail_fast = True
    _reconnect.lost = False
    try:
        yield
    finally:
        _reconnect.fail_fast, _reconnect.lost = previous


def mark_lost():
    if getattr(_reconnect, "fail_fast", False):
        _reconnect.lost = True


def connection_lost():
    """Whether the downloader was unreachable at some point in this
    reconnect_without_waiting() block."""
    return getattr(_reconnect, "lost", False)


def _wait_to_reconnect(seconds, wanted):
    """Sleep between reconnects, but end early once the device is not wanted."""
    if wanted is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + seconds
    while wanted() and (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(remaining, WANTED_CHECK_INTERVAL))


def get_device(wanted=None):
    """Wait for a connected device.

    wanted: Optional callable. Once it returns False, stop waiting and return None.
    """
    attempts = 0
    while wanted is None or wanted():
        try:
            if check_device(shared_state.values["device"]):
                break
        except (
            AttributeError,
            KeyError,
            TokenExpiredException,
            RequestTimeoutException,
            MYJDException,
        ):
            pass
        attempts += 1

        shared_state.update("device", False)

        if getattr(_reconnect, "fail_fast", False):
            mark_lost()
            raise MYJDException("JDownloader is not connected")

        # Determine sleep time based on failure count
        if attempts <= 10:
            # First 10 failures: 3 seconds
            sleep_time = 3
            if attempts == 10:
                warn(
                    translate(
                        "WARNING: {attempts} consecutive JDownloader connection errors. Switching to 1-minute intervals.",
                        attempts=attempts,
                    )
                )
        elif attempts <= 15:
            # Next 5 failures (11-15): 1 minute
            sleep_time = 60
            if attempts % 10 == 0:
                warn(
                    translate(
                        "WARNING: {attempts} consecutive JDownloader connection errors. Please check your credentials!",
                        attempts=attempts,
                    )
                )
            if attempts == 15:
                warn(
                    translate(
                        "WARNING: Still failing after {attempts} attempts. Switching to 5-minute intervals.",
                        attempts=attempts,
                    )
                )
        else:
            # After 15 failures: 5 minutes
            sleep_time = 300
            if attempts % 10 == 0:
                warn(
                    translate(
                        "WARNING: {attempts} consecutive JDownloader connection errors. Please check your credentials!",
                        attempts=attempts,
                    )
                )

        if connect_device():
            break

        _wait_to_reconnect(sleep_time, wanted)
    else:
        return None

    return shared_state.values["device"]


def run_device_request(request_name, request_fn, default=None, wanted=None):
    """
    Execute a JDownloader request with one graceful reconnect+retry on
    auth/timeout errors.

    Args:
        request_name: Human-readable operation label for logs
        request_fn: Callable accepting a connected device
        default: Value returned if both attempts fail
        wanted: Optional callable. Once it returns False, no further reconnect
            or attempt starts and default is returned
    """
    try:
        device = get_device() if wanted is None else get_device(wanted)
        if device is None:
            return default
        result = request_fn(device)
        if result is False:
            # The transport answers False when JDownloader can't be reached
            mark_lost()
        return result
    except (TokenExpiredException, RequestTimeoutException, MYJDException) as e:
        warn(
            translate(
                'JDownloader request "{request_name}" failed ({type_name}). Retrying once after reconnect...',
                request_name=request_name,
                type_name=type(e).__name__,
            )
        )

    shared_state.update("device", False)
    if wanted is not None and not wanted():
        return default
    if not connect_device():
        error(
            translate(
                'JDownloader reconnect failed while handling "{request_name}". Returning fallback result.',
                request_name=request_name,
            )
        )
        mark_lost()
        return default

    try:
        result = request_fn(shared_state.values["device"])
        if result is False:
            mark_lost()
        return result
    except (TokenExpiredException, RequestTimeoutException, MYJDException) as e:
        error(
            translate(
                'JDownloader request "{request_name}" failed after retry ({type_name}). Returning fallback result.',
                request_name=request_name,
                type_name=type(e).__name__,
            )
        )
        mark_lost()
        return default


def get_devices(user, password):
    jd = Myjdapi()
    jd.set_app_key("Quasarr")
    try:
        jd.connect(user, password)
        jd.update_devices()
        devices = jd.list_devices()
        return devices
    except (TokenExpiredException, RequestTimeoutException, MYJDException) as e:
        warn(translate("Error connecting to JDownloader: {error}", error=str(e)))
        return []


def set_device_settings():
    device = get_device()

    settings_to_enforce = [
        {
            "namespace": "org.jdownloader.settings.GeneralSettings",
            "storage": None,
            "setting": "AutoStartDownloadOption",
            "expected_value": "ALWAYS",  # Downloads must start automatically for Quasarr to work
        },
        {
            "namespace": "org.jdownloader.settings.GeneralSettings",
            "storage": None,
            "setting": "IfFileExistsAction",
            "expected_value": "SKIP_FILE",  # Prevents popups during download
        },
        {
            "namespace": "org.jdownloader.settings.GeneralSettings",
            "storage": None,
            "setting": "CleanupAfterDownloadAction",
            "expected_value": "NEVER",  # Links must be kept after download for Quasarr to work
        },
        {
            "namespace": "org.jdownloader.settings.GraphicalUserInterfaceSettings",
            "storage": None,
            "setting": "BannerEnabled",
            "expected_value": False,  # Removes UI clutter in JDownloader
        },
        {
            "namespace": "org.jdownloader.settings.GraphicalUserInterfaceSettings",
            "storage": None,
            "setting": "DonateButtonState",
            "expected_value": "CUSTOM_HIDDEN",  # Removes UI clutter in JDownloader
        },
        {
            "namespace": "org.jdownloader.extensions.extraction.ExtractionConfig",
            "storage": "cfg/org.jdownloader.extensions.extraction.ExtractionExtension",
            "setting": "DeleteArchiveFilesAfterExtractionAction",
            "expected_value": "NULL",  # "NULL" is the ENUM for "Delete files from Harddisk"
        },
        {
            "namespace": "org.jdownloader.extensions.extraction.ExtractionConfig",
            "storage": "cfg/org.jdownloader.extensions.extraction.ExtractionExtension",
            "setting": "IfFileExistsAction",
            "expected_value": "OVERWRITE_FILE",  # Prevents popups during extraction
        },
        {
            "namespace": "org.jdownloader.extensions.extraction.ExtractionConfig",
            "storage": "cfg/org.jdownloader.extensions.extraction.ExtractionExtension",
            "setting": "DeleteArchiveDownloadlinksAfterExtraction",
            "expected_value": False,  # Links must be kept after extraction for Quasarr to work
        },
        {
            "namespace": "org.jdownloader.gui.views.linkgrabber.addlinksdialog.LinkgrabberSettings",
            "storage": None,
            "setting": "OfflinePackageEnabled",
            "expected_value": False,  # Don't move offline links to extra package
        },
        {
            "namespace": "org.jdownloader.gui.views.linkgrabber.addlinksdialog.LinkgrabberSettings",
            "storage": None,
            "setting": "HandleOfflineOnConfirmLatestSelection",
            "expected_value": "INCLUDE_OFFLINE",  # Offline links must always be kept for Quasarr to handle packages
        },
        {
            "namespace": "org.jdownloader.gui.views.linkgrabber.addlinksdialog.LinkgrabberSettings",
            "storage": None,
            "setting": "AutoConfirmManagerHandleOffline",
            "expected_value": "INCLUDE_OFFLINE",  # Offline links must always be kept for Quasarr to handle packages
        },
        {
            "namespace": "org.jdownloader.gui.views.linkgrabber.addlinksdialog.LinkgrabberSettings",
            "storage": None,
            "setting": "DefaultOnAddedOfflineLinksAction",
            "expected_value": "INCLUDE_OFFLINE",  # Offline links must always be kept for Quasarr to handle packages
        },
    ]

    for setting in settings_to_enforce:
        namespace = setting["namespace"]
        storage = setting["storage"] or "null"
        name = setting["setting"]
        expected_value = setting["expected_value"]

        settings = device.config.get(namespace, storage, name)

        if settings != expected_value:
            success = device.config.set(namespace, storage, name, expected_value)

            location = f"{namespace}/{storage}" if storage != "null" else namespace
            log_setting(name, location, expected_value, success)

    settings_to_add = [
        {
            "namespace": "org.jdownloader.extensions.extraction.ExtractionConfig",
            "storage": "cfg/org.jdownloader.extensions.extraction.ExtractionExtension",
            "setting": "BlacklistPatterns",
            "expected_values": [
                ".*sample/.*",
                ".*Sample/.*",
                ".*\\.jpe?g",
                ".*\\.idx",
                ".*\\.sub",
                ".*\\.srt",
                ".*\\.nfo",
                ".*\\.bat",
                ".*\\.txt",
                ".*\\.exe",
                ".*\\.sfv",
            ],
        },
        {
            "namespace": "org.jdownloader.controlling.filter.LinkFilterSettings",
            "storage": "null",
            "setting": "FilterList",
            "expected_values": [
                {
                    "conditionFilter": {
                        "conditions": [],
                        "enabled": False,
                        "matchType": "IS_TRUE",
                    },
                    "created": 0,
                    "enabled": True,
                    "filenameFilter": {
                        "enabled": True,
                        "matchType": "CONTAINS",
                        "regex": ".*\\.(sfv|jpe?g|idx|srt|nfo|bat|txt|exe)$",
                        "useRegex": True,
                    },
                    "filesizeFilter": {
                        "enabled": False,
                        "from": 0,
                        "matchType": "BETWEEN",
                        "to": 0,
                    },
                    "filetypeFilter": {
                        "archivesEnabled": False,
                        "audioFilesEnabled": False,
                        "customs": None,
                        "docFilesEnabled": False,
                        "enabled": False,
                        "exeFilesEnabled": False,
                        "hashEnabled": False,
                        "imagesEnabled": False,
                        "matchType": "IS",
                        "subFilesEnabled": False,
                        "useRegex": False,
                        "videoFilesEnabled": False,
                    },
                    "hosterURLFilter": {
                        "enabled": False,
                        "matchType": "CONTAINS",
                        "regex": "",
                        "useRegex": False,
                    },
                    "matchAlwaysFilter": {"enabled": False},
                    "name": "Quasarr_Block_Files",
                    "onlineStatusFilter": {
                        "enabled": False,
                        "matchType": "IS",
                        "onlineStatus": "OFFLINE",
                    },
                    "originFilter": {
                        "enabled": False,
                        "matchType": "IS",
                        "origins": [],
                    },
                    "packagenameFilter": {
                        "enabled": False,
                        "matchType": "CONTAINS",
                        "regex": "",
                        "useRegex": False,
                    },
                    "pluginStatusFilter": {
                        "enabled": False,
                        "matchType": "IS",
                        "pluginStatus": "PREMIUM",
                    },
                    "sourceURLFilter": {
                        "enabled": False,
                        "matchType": "CONTAINS",
                        "regex": "",
                        "useRegex": False,
                    },
                    "testUrl": "",
                }
            ],
        },
    ]

    for setting in settings_to_add:
        namespace = setting["namespace"]
        storage = setting["storage"] or "null"
        name = setting["setting"]
        expected_values = setting["expected_values"]

        added_items = 0
        settings = device.config.get(namespace, storage, name)
        for item in expected_values:
            if item not in settings:
                settings.append(item)
                added_items += 1

        if added_items:
            success = device.config.set(namespace, storage, name, json.dumps(settings))

            location = f"{namespace}/{storage}" if storage != "null" else namespace
            status = translate("Added") if success else translate("Failed to add")
            info(
                translate(
                    '{status} {added_items} items to "{name}" in "{location}".',
                    status=status,
                    added_items=added_items,
                    name=name,
                    location=location,
                )
            )


def update_jdownloader():
    try:
        if not get_device():
            set_device_from_config()
        device = get_device()

        if device:
            try:
                current_state = device.downloadcontroller.get_current_state()
                is_collecting = device.linkgrabber.is_collecting()
                update_available = device.update.update_available()

                if (current_state.lower() == "idle") and (
                    not is_collecting and update_available
                ):
                    info(translate("JDownloader update ready. Starting update..."))
                    device.update.restart_and_update()
            except TokenExpiredException:
                return False
            return True
        else:
            return False
    except MYJDException as e:
        info(translate("Error updating JDownloader: {e}", e=e))
        return False


def start_downloads():
    try:
        if not get_device():
            set_device_from_config()
        device = get_device()

        if device:
            try:
                return device.downloadcontroller.start_downloads()
            except TokenExpiredException:
                return False
        else:
            return False
    except MYJDException as e:
        info(translate("Error starting Downloads: {e}", e=e))
        return False
