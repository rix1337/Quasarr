# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
import sys
from urllib.parse import urlsplit

__version__ = "9.1.9"

_LATEST_RELEASE_API_URL = "https://api.github.com/repos/rix1337/Quasarr/releases/latest"
_LATEST_RELEASE_WEB_URL = "https://github.com/rix1337/Quasarr/releases/latest"
_latest_etag = None
_latest_tag = None


def get_version():
    return __version__


def get_client_user_agent():
    """Identify Quasarr on service-to-service HTTP requests."""
    return f"Quasarr/{get_version()}"


def _get_latest_version_from_redirect(requests_module, timeout):
    """Fallback to GitHub's web redirect when the REST API is rate-limited."""
    try:
        resp = requests_module.get(
            _LATEST_RELEASE_WEB_URL,
            headers={"User-Agent": get_client_user_agent()},
            timeout=timeout,
            allow_redirects=False,
        )
    except Exception:
        return None

    if resp.status_code not in (301, 302, 303, 307, 308):
        return None

    resp_headers = getattr(resp, "headers", None) or {}
    location = resp_headers.get("Location") or resp_headers.get("location") or ""
    path = urlsplit(location).path.rstrip("/")
    marker = "/releases/tag/"
    if marker not in path:
        return None

    tag = path.split(marker, 1)[1].strip()
    if not tag or "/" in tag:
        return None
    return tag


def get_latest_version():
    """
    Query GitHub API for the latest release of the Quasarr repository.
    Returns the tag name string (e.g. "1.5.0" or "1.4.2a1").
    Uses ETag conditional requests to avoid consuming rate limit and falls
    back to GitHub's latest release redirect on HTTP 403/429 rate limits.
    Raises RuntimeError on HTTP errors.
    """
    global _latest_etag, _latest_tag

    try:
        import requests
    except ImportError:
        return __version__

    from quasarr.constants import SESSION_REQUEST_TIMEOUT_SECONDS

    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": get_client_user_agent(),
    }
    if _latest_etag and _latest_tag:
        headers["If-None-Match"] = _latest_etag

    resp = requests.get(
        _LATEST_RELEASE_API_URL,
        headers=headers,
        timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
    )
    if resp.status_code == 304 and _latest_tag:
        return _latest_tag

    if resp.status_code in (403, 429):
        fallback_tag = _get_latest_version_from_redirect(
            requests, SESSION_REQUEST_TIMEOUT_SECONDS
        )
        if fallback_tag:
            _latest_tag = fallback_tag
            return fallback_tag

    if resp.status_code != 200:
        raise RuntimeError(f"GitHub API error: {resp.status_code} {resp.text}")
    data = resp.json()
    tag = data.get("tag_name") or data.get("name")
    if not tag:
        raise RuntimeError("Could not find tag_name in GitHub response")

    _latest_tag = tag
    resp_headers = getattr(resp, "headers", None) or {}
    etag = resp_headers.get("ETag") or resp_headers.get("etag")
    if etag:
        _latest_etag = etag
    return tag


def _version_key(v):
    """
    Normalize a version string into a tuple for comparisons.
    E.g. "1.4.2a3" -> (1, 4, 2, 'a', 3), "1.4.2" -> (1, 4, 2, '', 0)
    """
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*)([a-z]?)([0-9]*)$", v)
    if not m:
        clean = re.sub(r"[^\d.]", "", v)
        parts = clean.split(".")
        nums = tuple(int(x) for x in parts if x.isdigit())
        return nums + ("", 0)
    base, alpha, num = m.groups()
    nums = tuple(int(x) for x in base.split("."))
    suffix_num = int(num) if num.isdigit() else 0
    return nums + (alpha or "", suffix_num)


def is_newer(latest, current):
    """
    Return True if latest > current using semantic+alpha comparison.
    """
    return _version_key(latest) > _version_key(current)


def newer_version_available():
    """
    Check local vs. GitHub latest version.
    Returns the latest version string if a newer release is available,
    otherwise returns None.
    """
    try:
        current = get_version()
        latest = get_latest_version()
    except:
        raise
    if is_newer(latest, current):
        return latest
    return None


def create_version_file():
    version = get_version()
    version_clean = re.sub(r"[^\d.]", "", version)
    if "a" in version:
        suffix = version.split("a")[1]
    else:
        suffix = 0
    version_split = version_clean.split(".")
    version_info = [
        "VSVersionInfo(",
        "  ffi=FixedFileInfo(",
        "    filevers=("
        + str(int(version_split[0]))
        + ", "
        + str(int(version_split[1]))
        + ", "
        + str(int(version_split[2]))
        + ", "
        + str(int(suffix))
        + "),",
        "    prodvers=("
        + str(int(version_split[0]))
        + ", "
        + str(int(version_split[1]))
        + ", "
        + str(int(version_split[2]))
        + ", "
        + str(int(suffix))
        + "),",
        "    mask=0x3f,",
        "    flags=0x0,",
        "    OS=0x4,",
        "    fileType=0x1,",
        "    subtype=0x0,",
        "    date=(0, 0)",
        "    ),",
        "  kids=[",
        "    StringFileInfo(",
        "      [",
        "      StringTable(",
        "        u'040704b0',",
        "        [StringStruct(u'CompanyName', u'RiX'),",
        "        StringStruct(u'FileDescription', u'Quasarr'),",
        "        StringStruct(u'FileVersion', u'"
        + str(int(version_split[0]))
        + "."
        + str(int(version_split[1]))
        + "."
        + str(int(version_split[2]))
        + "."
        + str(int(suffix))
        + "'),",
        "        StringStruct(u'InternalName', u'Quasarr'),",
        "        StringStruct(u'LegalCopyright', u'Copyright © RiX'),",
        "        StringStruct(u'OriginalFilename', u'Quasarr.exe'),",
        "        StringStruct(u'ProductName', u'Quasarr'),",
        "        StringStruct(u'ProductVersion', u'"
        + str(int(version_split[0]))
        + "."
        + str(int(version_split[1]))
        + "."
        + str(int(version_split[2]))
        + "."
        + str(int(suffix))
        + "')])",
        "      ]),",
        "    VarFileInfo([VarStruct(u'Translation', [1031, 1200])])",
        "  ]",
        ")",
    ]
    print(
        "\n".join(version_info),
        file=open("file_version_info.txt", "w", encoding="utf-8"),
    )


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--create-version-file":
        create_version_file()
    else:
        print(get_version())
