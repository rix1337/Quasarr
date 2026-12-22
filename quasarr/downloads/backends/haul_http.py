"""Haul REST transport and configuration validation."""

import re

import requests

from quasarr.constants import FALLBACK_USER_AGENT, SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.downloads.backends.config import log_setting
from quasarr.downloads.backends.locations import normalize_root, normalize_url
from quasarr.i18n import LogMessage

_RETRYABLE_READ = {429, 500, 502, 503, 504}
# What Quasarr needs for downloads without a user, as it sets it in JDownloader.
_SETTINGS = {
    "autoExtract": True,
    "deleteArchives": True,
    "removeArchiveDownloads": False,
    "askArchivePassword": False,
}


class HaulReadError(Exception):
    """The API did not return an authoritative read."""

    def __init__(self, status=None):
        self.status = status


class HaulHTTP:
    def __init__(self, config, user_agent=None):
        self.url = normalize_url(config.get("url"))
        self.token = config.get("token")
        self.user_agent = user_agent or FALLBACK_USER_AGENT

    def send(self, method, path, **kwargs):
        try:
            return requests.request(
                method,
                self.url + "/api/" + path,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "User-Agent": self.user_agent,
                },
                timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException:
            return None

    def read(self, path, **kwargs):
        for _ in range(2):
            response = self.send("GET", path, **kwargs)
            if response is not None and response.status_code not in _RETRYABLE_READ:
                break
        if response is None or response.status_code != 200:
            raise HaulReadError(None if response is None else response.status_code)
        try:
            return response.json()
        except ValueError:
            raise HaulReadError(200) from None

    def configure(self):
        """Change the settings Quasarr needs and return those Haul then reports."""
        settings = self.read("settings")
        if not isinstance(settings, dict):
            return settings
        changes = {
            name: value
            for name, value in _SETTINGS.items()
            if name in settings and settings[name] != value
        }
        if not changes:
            return settings
        self.send("PUT", "settings", json={**settings, **changes})
        # Haul ignores fields it does not know, so only a second read is proof.
        settings = self.read("settings")
        for name, value in changes.items():
            applied = isinstance(settings, dict) and settings.get(name) is value
            log_setting(name, "Haul", value, applied)
        return settings

    def validate(self, config, *, require_extraction=True, configure=False):
        result = dict(configured=False, reachable=False, ready=False)
        import_root = config.get("import_root", "")
        if not self.url:
            reason = LogMessage("Enter a valid Haul base URL.")
        elif not isinstance(self.token, str) or not re.fullmatch(r"[!-~]+", self.token):
            reason = LogMessage("Enter a valid Haul API token.")
        elif import_root and not normalize_root(import_root):
            reason = LogMessage("The Haul import path must be absolute.")
        else:
            result["configured"] = True
            try:
                settings = self.configure() if configure else self.read("settings")
            except HaulReadError as exc:
                result["reachable"] = exc.status is not None
                if exc.status in {401, 403}:
                    reason = LogMessage("Haul rejected the API token.")
                else:
                    reason = LogMessage("The Haul settings API is unavailable.")
            else:
                result["reachable"] = True
                reason = _settings_problem(
                    settings, config.get("done_dir"), require_extraction
                )
                if not reason:
                    result.update(
                        ready=True,
                        url=self.url,
                        done_dir=normalize_root(settings["doneDir"]),
                    )
        return dict(result, reason=reason)


def _settings_problem(settings, expected_root, require_extraction):
    root = normalize_root(settings.get("doneDir")) if isinstance(settings, dict) else ""
    if not root:
        return LogMessage("Haul did not report a valid completed folder.")
    if expected_root and root != normalize_root(expected_root):
        return LogMessage("Haul's completed folder changed.")
    if not require_extraction:
        return ""
    if settings.get("autoExtract") is not True:
        return LogMessage("Enable automatic extraction in Haul.")
    tools = settings.get("extractors")
    if (
        not isinstance(tools, list)
        or not tools
        or not all(isinstance(tool, str) and tool.strip() for tool in tools)
    ):
        return LogMessage("Install an archive extractor for Haul.")
    if settings.get("removeArchiveDownloads") is not False:
        return LogMessage("Disable removal of archive downloads in Haul.")
    # Versions without these options do not report them.
    if settings.get("deleteArchives", True) is not True:
        return LogMessage("Enable deleting archives after extraction in Haul.")
    if settings.get("askArchivePassword", False) is not False:
        return LogMessage("Disable asking for archive passwords in Haul.")
    return ""


def validate_config(config, configure=False):
    return HaulHTTP(config).validate(config, configure=configure)
