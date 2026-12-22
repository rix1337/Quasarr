"""Haul REST transport and configuration validation."""

import re
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit, urlunsplit

import requests

from quasarr.constants import FALLBACK_USER_AGENT, SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.i18n import LogMessage

_RETRYABLE_READ = {429, 500, 502, 503, 504}


class HaulReadError(Exception):
    """The API did not return an authoritative read."""

    def __init__(self, status=None):
        self.status = status


def normalize_url(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if any(char.isspace() or ord(char) < 32 for char in value) or any(
        char in value for char in "?#\\"
    ):
        return ""
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return ""
    if (
        parts.scheme not in {"https", "http"}
        or not hostname
        or parts.username is not None
    ):
        return ""
    if port == 0 or parts.netloc.endswith(":"):
        return ""
    host = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None and (parts.scheme, port) not in {("http", 80), ("https", 443)}:
        host += f":{port}"
    segments = parts.path.strip("/").split("/")
    if (
        any(
            re.fullmatch(r"[A-Za-z0-9._~-]+", part) is None or part in {".", ".."}
            for part in segments
            if part
        )
        or "" in segments[1:]
    ):
        return ""
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


def normalize_root(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(char) < 32 for char in value)
    ):
        return ""
    value = value.strip()
    path = (
        PureWindowsPath(value)
        if re.match(r"^[A-Za-z]:|^\\\\", value)
        else PurePosixPath(value)
    )
    if not path.is_absolute() or ".." in path.parts:
        return ""
    return str(path)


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

    def validate(self, config, *, require_extraction=True):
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
                settings = self.read("settings")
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
    return ""


def validate_config(config):
    return HaulHTTP(config).validate(config)
