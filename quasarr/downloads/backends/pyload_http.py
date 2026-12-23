"""pyLoad-ng API transport and configuration validation."""

import re
import threading
import time

import requests

from quasarr.constants import FALLBACK_USER_AGENT, SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.downloads.backends.config import log_setting
from quasarr.downloads.backends.locations import normalize_root, normalize_url
from quasarr.i18n import LogMessage

# pyLoad answers 100 requests per minute and address, so polls share one read.
READ_TTL_SECONDS = 10
RATE_LIMIT_WINDOW_SECONDS = 60

# pyLoad's DownloadStatus value
DOWNLOADING = 12

# What Quasarr needs for downloads without a user, as it sets it in JDownloader.
# pyLoad starts the plugin when it is activated, so that comes last.
_SETTINGS = (
    ("core", "general", "folder_per_package", True),
    ("plugin", "ExtractArchive", "waitall", False),
    ("plugin", "ExtractArchive", "destination", ""),
    ("plugin", "ExtractArchive", "delete", True),
    ("plugin", "ExtractArchive", "deltotrash", False),
    ("plugin", "ExtractArchive", "enabled", True),
)

_RETRYABLE_READ = {500, 502, 503, 504}
_reads_lock = threading.Lock()
_reads = {}

_PACKAGE_FIELDS = {"pid": int, "name": str, "folder": str, "password": str}
_LINK_FIELDS = {
    "fid": int,
    "url": str,
    "name": str,
    "plugin": str,
    "size": int,
    "status": int,
}


class PyloadReadError(Exception):
    """The API did not return an authoritative read."""

    def __init__(self, status=None, error=""):
        self.status = status
        self.error = error


class PyloadHTTP:
    def __init__(self, config, user_agent=None):
        self.url = normalize_url(config.get("url"))
        self.token = config.get("token")
        self.user_agent = user_agent or FALLBACK_USER_AGENT

    def _request(self, method, function, **kwargs):
        try:
            return requests.request(
                method,
                f"{self.url}/api/{function}",
                headers={"X-API-Key": self.token, "User-Agent": self.user_agent},
                timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException:
            return None

    def send(self, function, *, wait=False, **body):
        """Run a changing call. None means that its outcome is not known.

        Only a grab waits for the rate limit. Polls repeat what was refused.
        """
        try:
            response = self._request("POST", function, json=body)
            if wait and response is not None and response.status_code == 429:
                time.sleep(_retry_after(response))
                response = self._request("POST", function, json=body)
            return response
        finally:
            key = (self.url, self.token)
            with _reads_lock:
                if key in _reads:
                    _reads[key] = (_reads[key][0], None, _reads[key][2])

    def read(self, function, **params):
        for _ in range(2):
            response = self._request("GET", function, params=params)
            if response is not None and response.status_code not in _RETRYABLE_READ:
                break
        if response is None:
            raise PyloadReadError()
        try:
            body = response.json()
        except ValueError:
            raise PyloadReadError(response.status_code) from None
        if response.status_code != 200:
            error = body.get("error") if isinstance(body, dict) else ""
            raise PyloadReadError(response.status_code, str(error or ""))
        return body

    def state(self):
        """All packages, the bytes left and speed per running link, and the pause switch."""
        key = (self.url, self.token)
        with _reads_lock:
            read_at, result, good = _reads.get(key, (0, None, None))
            if result is None or time.monotonic() - read_at >= READ_TTL_SECONDS:
                try:
                    result = self._state()
                    good = (time.monotonic(), result)
                except PyloadReadError as exc:
                    result = exc
                    if exc.status != 429:
                        # A read from before an outage must not bring back its time.
                        good = None
                    elif (
                        good is not None
                        and time.monotonic() - good[0] < RATE_LIMIT_WINDOW_SECONDS
                    ):
                        # Too many requests is not an outage.
                        result = good[1]
                _reads[key] = (time.monotonic(), result, good)
        if isinstance(result, PyloadReadError):
            raise result
        return result

    def packages(self):
        """All packages, read now."""
        # Quasarr only ever moves packages out of the collector, so read it first.
        packages = [
            dict(package, collector=collector)
            for collector, function in (
                (True, "getCollectorData"),
                (False, "getQueueData"),
            )
            for package in _packages(self.read(function))
        ]
        if len({package["pid"] for package in packages}) != len(packages):
            raise PyloadReadError(200)
        return packages

    def storage_folder(self):
        """The folder pyLoad downloads to, read now."""
        return self.read("getConfigValue", category="general", option="storage_folder")

    def _state(self):
        read_at = time.monotonic()
        packages = self.packages()
        loading = any(
            link["status"] == DOWNLOADING
            for package in packages
            for link in package["links"]
        )
        running = self.read("statusDownloads") if loading else []
        server = self.read("statusServer")
        if (
            not isinstance(running, list)
            or not all(
                _has(row, {"fid": int, "bleft": int, "size": int, "speed": int})
                for row in running
            )
            or not _has(server, {"pause": bool, "download": bool})
        ):
            raise PyloadReadError(200)
        # Read last, so that the folder still applied to the packages above.
        storage_folder = normalize_root(self.storage_folder())
        if not storage_folder:
            raise PyloadReadError(200)
        return {
            "read_at": read_at,
            "storage_folder": storage_folder,
            "packages": packages,
            "left": {row["fid"]: row["bleft"] for row in running},
            "speed": {row["fid"]: row["speed"] for row in running},
            # Paused by hand, or outside the download hours set in pyLoad.
            "paused": server["pause"] or not server["download"],
        }

    def package(self, package_id):
        """One package as pyLoad has it now, or None if it is gone."""
        try:
            package = self.read("getPackageData", package_id=package_id)
        except PyloadReadError as exc:
            # pyLoad answers 500 for an unknown package, and for real errors.
            if exc.status != 500:
                raise
            return None
        _packages([package])
        if type(package.get("dest")) is not int:
            raise PyloadReadError(200)
        return dict(package, collector=package["dest"] == 0)

    def validate(self, config, *, configure=False):
        result = dict(configured=False, reachable=False, ready=False)
        import_root = config.get("import_root", "")
        if not self.url:
            reason = LogMessage("Enter a valid pyLoad base URL.")
        elif not isinstance(self.token, str) or not re.fullmatch(r"[!-~]+", self.token):
            reason = LogMessage("Enter a valid pyLoad API key.")
        elif import_root and not normalize_root(import_root):
            reason = LogMessage("The pyLoad folder path must be absolute.")
        else:
            result["configured"] = True
            try:
                settings = self._settings(configure)
            except PyloadReadError as exc:
                result["reachable"] = exc.status is not None
                reason = _read_problem(exc)
            else:
                result["reachable"] = True
                reason = _settings_problem(settings, config)
                if not reason:
                    result.update(
                        ready=True,
                        url=self.url,
                        done_dir=normalize_root(settings["storage_folder"]),
                    )
        return dict(result, reason=reason)

    def _settings(self, configure):
        """Read what Quasarr depends on, after changing what does not fit."""
        version = self.read("getServerVersion")
        match = re.match(r"(\d+)\.(\d+)", version) if isinstance(version, str) else None
        if match is None or (int(match[1]), int(match[2])) < (0, 5):
            raise PyloadReadError(404)
        # Needs the "List" permission, which every later poll depends on.
        self.read("statusServer")
        settings = {"storage_folder": self.storage_folder()}
        for section, category, option, wanted in _SETTINGS:
            where = {"category": category, "option": option, "section": section}
            value = self.read("getConfigValue", **where)
            if configure and value != wanted:
                response = self.send("setConfigValue", value=wanted, **where)
                # pyLoad answers 200 even if it ignored the change, and a lost
                # answer may have changed it. Only its own value tells.
                if response is None or response.status_code == 200:
                    value = self.read("getConfigValue", **where)
                log_setting(option, f"pyLoad/{category}", wanted, value == wanted)
            settings[option] = value
        return settings


def _retry_after(response):
    try:
        seconds = int(response.headers.get("Retry-After", ""))
    except ValueError:
        seconds = RATE_LIMIT_WINDOW_SECONDS
    return max(1, min(seconds + 1, RATE_LIMIT_WINDOW_SECONDS))


def _has(row, fields):
    return isinstance(row, dict) and all(
        type(row.get(name)) is kind for name, kind in fields.items()
    )


def _packages(packages):
    if not isinstance(packages, list) or not all(
        _has(package, _PACKAGE_FIELDS)
        and isinstance(package.get("links"), list)
        and all(_has(link, _LINK_FIELDS) for link in package["links"])
        for package in packages
    ):
        raise PyloadReadError(200)
    return packages


def _read_problem(exc):
    if exc.status == 401 and "denied" in exc.error.lower():
        return LogMessage(
            "The pyLoad user needs the permissions List, Add, Modify, Delete and Settings."
        )
    if exc.status == 401 and "key" in exc.error.lower():
        return LogMessage("pyLoad rejected the API key.")
    if exc.status in {200, 301, 302, 307, 308, 401, 403, 404, 405}:
        return LogMessage(
            "No pyLoad-ng API with API key support found. pyLoad 0.4 is not supported."
        )
    return LogMessage("The pyLoad API is unavailable.")


def _settings_problem(settings, config):
    root = normalize_root(settings["storage_folder"])
    expected = config.get("done_dir")
    if not root:
        return LogMessage("pyLoad did not report an absolute download folder.")
    if expected and root != normalize_root(expected):
        return LogMessage("pyLoad's download folder changed.")
    if settings["folder_per_package"] is not True:
        return LogMessage("Turn on a folder for each package in pyLoad.")
    if settings["enabled"] is not True:
        return LogMessage("Activate the ExtractArchive plugin in pyLoad.")
    if settings["waitall"] is not False:
        return LogMessage(
            "In ExtractArchive, turn off waiting for all downloads before extracting."
        )
    if settings["destination"]:
        return LogMessage("In ExtractArchive, leave the extraction folder empty.")
    if settings["delete"] is not True or settings["deltotrash"] is not False:
        return LogMessage(
            "pyLoad could not enable archive cleanup. Check the API key’s Settings permission."
        )
    return ""


def validate_config(config, configure=False):
    return PyloadHTTP(config).validate(config, configure=configure)
