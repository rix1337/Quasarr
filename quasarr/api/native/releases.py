# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""Native release identifiers and release serialization.

A release identifier is the release reference that search hands to download
(source key, source URL, title, size, password, IMDb ID), sealed with
deterministic authenticated encryption (AES-SIV) under a key bound to this
installation. The same release always gets the same identifier, the
identifier survives restarts without server-side state, and neither the
source URL nor the archive password is readable by clients.
"""

import base64
import json
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlparse

from Cryptodome.Cipher import AES

from quasarr.downloads.backends import config
from quasarr.providers import shared_state
from quasarr.providers.utils import normalize_download_title, parse_payload
from quasarr.storage.config import native_release_secret
from quasarr.storage.publish_dates import (
    EstimatedDate,
    fallback_date,
    store_dates,
)

RELEASE_ID_PREFIX = "r1."
_TOKEN_VERSION = 1


class InvalidReleaseId(ValueError):
    pass


def _b64encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text):
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def encode_release_id(reference):
    """Seal a release reference dict into a stable, opaque identifier."""
    fields = [
        _TOKEN_VERSION,
        reference.get("source_key") or "",
        reference.get("url") or "",
        reference.get("title") or "",
        reference.get("size_mb") or "",
        reference.get("password") or "",
        reference.get("imdb_id") or "",
    ]
    plain = zlib.compress(
        json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode()
    )
    cipher = AES.new(native_release_secret(), AES.MODE_SIV)
    ciphertext, tag = cipher.encrypt_and_digest(plain)
    return RELEASE_ID_PREFIX + _b64encode(tag + ciphertext)


def decode_release_id(release_id):
    """Open a release identifier; raise InvalidReleaseId if it is not ours."""
    if not isinstance(release_id, str) or not release_id.startswith(RELEASE_ID_PREFIX):
        raise InvalidReleaseId("Unknown release identifier format")
    try:
        raw = _b64decode(release_id[len(RELEASE_ID_PREFIX) :])
        tag, ciphertext = raw[:16], raw[16:]
        cipher = AES.new(native_release_secret(), AES.MODE_SIV)
        plain = cipher.decrypt_and_verify(ciphertext, tag)
        fields = json.loads(zlib.decompress(plain).decode())
    except (ValueError, KeyError, zlib.error, UnicodeDecodeError) as e:
        raise InvalidReleaseId("Release identifier is invalid or expired") from e
    if not isinstance(fields, list) or len(fields) != 7 or fields[0] != 1:
        raise InvalidReleaseId("Unsupported release identifier version")
    _, source_key, url, title, size_mb, password, imdb_id = fields
    return {
        "source_key": source_key or None,
        "url": url,
        "title": title,
        "size_mb": size_mb or None,
        "password": password or None,
        "imdb_id": imdb_id or None,
    }


def reference_from_search_release(release):
    """Read the release reference that search encoded in its download link."""
    details = release.get("details", {}) if isinstance(release, dict) else {}
    link = str(details.get("link") or "")
    payload = parse_qs(urlparse(link).query).get("payload", [None])[0]
    if not payload:
        return None
    try:
        reference = parse_payload(payload)
    except (ValueError, UnicodeDecodeError):
        return None
    if not reference.get("source_key") and details.get("hostname"):
        reference["source_key"] = str(details["hostname"]).lower()
    return reference


def _size_bytes(size_mb):
    try:
        value = float(size_mb)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return int(value * 1024 * 1024)


def _published(date_value):
    if not date_value:
        return None, False
    estimated = isinstance(date_value, EstimatedDate)
    text = str(date_value).strip()
    try:
        published = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        if not estimated:
            return None, False
        # Some sources estimate in local time as YYYY-MM-DD HH:MM:SS. Stored
        # estimates keep that format, so it must stay readable here.
        try:
            published = datetime.fromisoformat(text).astimezone()
        except ValueError:
            return None, False
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    iso = published.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return iso, estimated


def with_readable_dates(releases):
    """Copies of the releases, with a stable estimate for every date that is
    missing or unreadable, as in the legacy API."""
    all_details = [release.get("details", {}) for release in releases]
    dates = store_dates(
        [
            details.get("date")
            if _published(details.get("date"))[0]
            else fallback_date(
                str(details.get("hostname", "")),
                str(details.get("source", "") or "")
                + "\0"
                + str(details.get("title", "")),
            )
            for details in all_details
        ]
    )
    return [
        {**release, "details": {**details, "date": date}}
        for release, details, date in zip(releases, all_details, dates, strict=True)
    ]


def serialize_release(release, category, sources, release_id=None):
    """Native representation of a release found by search.

    Only facts known at search time are included. Whether a download needs a
    CAPTCHA, which hosters it offers and the final file names become known
    once the release is grabbed and appear on the download resource.
    """
    reference = reference_from_search_release(release)
    if reference is None:
        return None
    details = release.get("details", {})
    title = normalize_download_title(reference.get("title") or details.get("title"))
    if not title:
        return None

    source_key = (reference.get("source_key") or "").lower() or None
    source = sources.get(source_key) if source_key else None
    published_at, estimated = _published(details.get("date"))
    size_bytes = _size_bytes(reference.get("size_mb"))

    warnings = []
    if published_at and estimated:
        warnings.append("published_at_estimated")
    if size_bytes is None:
        warnings.append("size_unknown")

    return {
        "id": release_id or encode_release_id(reference),
        "title": title,
        "source": {
            "key": source_key,
            "language": getattr(source, "language", None) if source else None,
        },
        "category": category,
        "imdb_id": reference.get("imdb_id"),
        "size_bytes": size_bytes,
        "published_at": published_at,
        "published_at_estimated": bool(published_at and estimated),
        "download": {
            "client": config.selected_backend(shared_state) or "none",
            "archive_password_known": bool(reference.get("password")),
            "interaction_known": False,
        },
        "warnings": warnings,
    }


def serialize_release_reference(release_id, reference, sources):
    """Native representation of a release rebuilt from its identifier alone."""
    source_key = (reference.get("source_key") or "").lower() or None
    source = sources.get(source_key) if source_key else None
    size_bytes = _size_bytes(reference.get("size_mb"))
    return {
        "id": release_id,
        "title": normalize_download_title(reference.get("title")),
        "source": {
            "key": source_key,
            "language": getattr(source, "language", None) if source else None,
        },
        "imdb_id": reference.get("imdb_id"),
        "size_bytes": size_bytes,
        "download": {
            "client": config.selected_backend(shared_state) or "none",
            "archive_password_known": bool(reference.get("password")),
            "interaction_known": False,
        },
        "warnings": [] if size_bytes is not None else ["size_unknown"],
    }
