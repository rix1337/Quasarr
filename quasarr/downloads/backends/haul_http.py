"""Haul REST transport and configuration validation."""

import re

import requests

from quasarr.constants import FALLBACK_USER_AGENT, SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.downloads.backends.locations import normalize_root, normalize_url
from quasarr.i18n import LogMessage

_RETRYABLE_READ = {429, 500, 502, 503, 504}
# The first version that takes extraction options for a single package and reports the
# status of a package as a whole.
MIN_VERSION = (0, 1, 24)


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


def _is_supported(version):
    numbers = (
        re.match(r"(\d+)\.(\d+)\.(\d+)", version) if type(version) is str else None
    )
    return numbers is not None and tuple(map(int, numbers.groups())) >= MIN_VERSION


def _settings_problem(settings, expected_root, require_extraction):
    root = normalize_root(settings.get("doneDir")) if isinstance(settings, dict) else ""
    if root and not _is_supported(settings.get("version")):
        return LogMessage("Update Haul to version 0.1.24 or newer.")
    if not root:
        return LogMessage("Haul did not report a valid completed folder.")
    if expected_root and root != normalize_root(expected_root):
        return LogMessage("Haul's completed folder changed.")
    if not require_extraction:
        return ""
    tools = settings.get("extractors")
    if (
        not isinstance(tools, list)
        or not tools
        or not all(isinstance(tool, str) and tool.strip() for tool in tools)
    ):
        return LogMessage("Install an archive extractor for Haul.")
    return ""


def validate_config(config, configure=False):
    # Every package brings its own options, so Haul's settings are never changed.
    return HaulHTTP(config).validate(config)
