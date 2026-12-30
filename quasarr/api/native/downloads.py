# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""Native download resources.

Downloads are read from the same package snapshot that feeds the
SABnzbd-compatible queue and history (protected DB, failed DB and the jobs of
JDownloader, Haul and pyLoad). The only native-specific state is the origin of
downloads created through the native API: the release they came from, so a
failed download can be retried and keeps its original release title.
"""

import json
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote

from quasarr.downloads import detect_crypter
from quasarr.downloads.packages import collect_packages
from quasarr.downloads.packages.jd_status import is_quasarr_package
from quasarr.providers import shared_state
from quasarr.storage.categories import (
    download_categories_reader,
    get_download_category_from_package_id,
)

ORIGINS_TABLE = "native_downloads"
SNAPSHOT_TTL_SECONDS = 2
HELPER_STALE_SECONDS = 300
# Origins of downloads removed outside the native API (SABnzbd API, the web
# UI, the downloader itself) are dropped once their package is gone. Young
# origins are kept so a grab racing a snapshot is never pruned.
ORIGIN_PRUNE_INTERVAL_SECONDS = 600
ORIGIN_MIN_AGE_SECONDS = 900

STATES = (
    "awaiting_interaction",
    "queued",
    "downloading",
    "paused",
    "extracting",
    "completed",
    "failed",
)

_snapshot_lock = threading.Lock()
_snapshot = {"at": 0.0, "started": 0.0, "records": None, "unread": ()}
_last_prune = {"at": 0.0}

# Grabs handed to the downloader, which can take a while to show the package. Until it does, the download is listed as queued so it neither
# disappears nor gets grabbed again. A CAPTCHA keeps it pending, as solving
# one hands the links to the downloader too.
PENDING_GRAB_SECONDS = 600
_pending_lock = threading.Lock()
_pending = {}


def mark_pending(package_id):
    with _pending_lock:
        _pending[package_id] = time.monotonic()


def clear_pending(package_id):
    with _pending_lock:
        _pending.pop(package_id, None)


def _settle_pending(protected_ids, found_ids, read_at):
    """The grabs still pending after a read of the packages started at read_at."""
    now = time.monotonic()
    with _pending_lock:
        for package_id in protected_ids & _pending.keys():
            _pending[package_id] = now
        for package_id in found_ids & _pending.keys():
            # A read that started before the grab can't have seen its package
            if _pending[package_id] < read_at:
                del _pending[package_id]
        for package_id, since in list(_pending.items()):
            if now - since > PENDING_GRAB_SECONDS:
                del _pending[package_id]
        return set(_pending)


def invalidate_snapshot():
    with _snapshot_lock:
        _snapshot["records"] = None


def package_snapshot(max_age=SNAPSHOT_TTL_SECONDS):
    """Package records, the downloaders that could not be read
    and when that read started.

    Both come from the same snapshot, so a concurrent refresh cannot pair
    records with another read's connection state.
    """
    with _snapshot_lock:
        package_records(max_age=max_age, _locked=True)
        return _snapshot["records"], _snapshot["unread"], _snapshot["started"]


def package_records(max_age=SNAPSHOT_TTL_SECONDS, _locked=False):
    """Quasarr package records, shared briefly between concurrent clients.

    Sonarr and Radarr refresh independently, so their requests within a couple
    of seconds share one snapshot instead of repeating the downloader reads.
    """
    if not _locked:
        with _snapshot_lock:
            return package_records(max_age=max_age, _locked=True)
    now = time.monotonic()
    if _snapshot["records"] is not None and now - _snapshot["at"] < max_age:
        return _snapshot["records"]
    started = time.monotonic()
    collected = collect_packages(shared_state)
    records = collected["packages"]
    _snapshot["records"] = records
    _snapshot["unread"] = tuple(collected.get("unread", ()))
    _snapshot["at"] = time.monotonic()
    _snapshot["started"] = started
    return records


# -----------------------------------------------------------------------------
# Origins of native downloads
# -----------------------------------------------------------------------------


def store_origin(package_id, release_id, reference, category, request_from):
    db = shared_state.get_db(ORIGINS_TABLE)
    existing = get_origin(package_id)
    created_at = (existing or {}).get("created_at") or _now_iso()
    db.update_store(
        package_id,
        json.dumps(
            {
                "release_id": release_id,
                "title": reference.get("title"),
                "source_key": (reference.get("source_key") or "").lower() or None,
                "imdb_id": reference.get("imdb_id"),
                "category": category,
                "client": request_from or None,
                "created_at": created_at,
            }
        ),
    )


def get_origin(package_id):
    raw = shared_state.get_db(ORIGINS_TABLE).retrieve(package_id)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def get_all_origins():
    origins = {}
    for key, raw in shared_state.get_db(ORIGINS_TABLE).retrieve_all_titles() or []:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict):
            origins[key] = data
    return origins


def delete_origin(package_id):
    shared_state.get_db(ORIGINS_TABLE).delete(package_id)


# Marks a failure that a failed retry put back. Only those are Quasarr's to
# drop again once the retried package shows up in the downloader after all.
# The value names the downloader the retry used, which may still have its links.
RESTORED_BY_RETRY = "restored_by_retry"


def _failure_data(raw):
    try:
        data = json.loads(raw)
        if isinstance(data, str):
            data = json.loads(data)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def restore_failure(package_id, raw, title, reason, downloader=None):
    """Put back the failure a retry replaced, so the download stays retryable."""
    data = _failure_data(raw) or {"title": title, "error": reason}
    data[RESTORED_BY_RETRY] = downloader or True
    shared_state.get_db("failed").update_store(package_id, json.dumps(json.dumps(data)))


def retire_restored_failure(package_id):
    """Drop a failure a retry put back, now that its package is in
    the downloader. Any other failure is left alone, also one recorded under the
    same ID since the package was read."""
    db = shared_state.get_db("failed")
    data = _failure_data(db.retrieve(package_id))
    if data and data.get(RESTORED_BY_RETRY):
        db.delete(package_id)


def only_in_quasarr(package_id):
    """Whether just Quasarr's own records hold a download, as far as anyone knows.

    An unreachable JDownloader counts with the packages it last reported, and
    with the links a failed retry may have left there.
    """
    records, _, _ = package_snapshot()
    kinds = {
        record.get("type")
        for record in records
        if package_id in (record.get("package_id"), record.get("comment"))
    }
    if not kinds or not kinds <= {"protected", "failed"}:
        return False
    failure = _failure_data(shared_state.get_db("failed").retrieve(package_id)) or {}
    return failure.get(RESTORED_BY_RETRY) in (None, "haul", "pyload")


def _age_seconds(created_at):
    try:
        created = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - created).total_seconds()


def prune_origins(origins, present_ids):
    """Drop origins of packages that no longer exist anywhere."""
    now = time.monotonic()
    if now - _last_prune["at"] < ORIGIN_PRUNE_INTERVAL_SECONDS:
        return
    _last_prune["at"] = now
    for package_id, origin in origins.items():
        if package_id in present_ids:
            continue
        age = _age_seconds(origin.get("created_at"))
        if age is not None and age >= ORIGIN_MIN_AGE_SECONDS:
            delete_origin(package_id)


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# -----------------------------------------------------------------------------
# State mapping
# -----------------------------------------------------------------------------


def automatic_solving_active():
    if not shared_state.values.get("helper_active"):
        return False
    last_seen = shared_state.values.get("helper_last_seen", 0) or 0
    return not (last_seen > 0 and time.time() - last_seen > HELPER_STALE_SECONDS)


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mb_to_bytes(value):
    try:
        return int(float(value) * 1024 * 1024)
    except (TypeError, ValueError, OverflowError):
        return None


def _progress(total, loaded, eta=None):
    total = total if total and total > 0 else None
    if total is None:
        return {
            "total_bytes": None,
            "downloaded_bytes": loaded if loaded else None,
            "percent": None,
            "eta_seconds": None,
        }
    loaded = min(max(loaded or 0, 0), total)
    return {
        "total_bytes": total,
        "downloaded_bytes": loaded,
        "percent": round(100.0 * loaded / total, 1),
        "eta_seconds": eta if eta is not None and eta >= 0 else None,
    }


def _interaction(package_id, data):
    links = data.get("links") or []
    mirrors = set()
    protections = set()
    for link in links:
        if isinstance(link, (list, tuple)):
            url = str(link[0]) if link else ""
            mirror = str(link[1]) if len(link) > 1 and link[1] else ""
        else:
            url, mirror = str(link), ""
        crypter = detect_crypter(url)
        if crypter:
            protections.add(crypter)
        if mirror and mirror.lower() != (crypter or ""):
            mirrors.add(mirror.lower())

    if data.get("disabled"):
        automatic = "exhausted"
    elif automatic_solving_active():
        automatic = "active"
    else:
        automatic = "unavailable"

    external = str(
        shared_state.values.get("external_address")
        or shared_state.values.get("internal_address")
        or ""
    ).rstrip("/")
    return {
        "type": "captcha",
        "url": f"{external}/captcha?package_id={quote(package_id)}",
        "automatic_solving": automatic,
        "link_protections": sorted(protections),
        "mirrors": sorted(mirrors),
    }


def _error(code, message):
    return {"code": code, "message": str(message) if message else None}


def serialize_record(record, origins, read_categories=None):
    """Map one package record to a native download, or None if not Quasarr's."""
    kind = record.get("type")
    details = record.get("details") or {}

    if kind == "protected":
        package_id = record.get("package_id")
    else:
        package_id = record.get("comment")
    if not is_quasarr_package(package_id):
        return None

    origin = origins.get(package_id) or {}
    error = record.get("error")
    interaction = None
    output_path = None

    if kind == "protected":
        data = record.get("data") or {}
        title = data.get("title") or details.get("title")
        state, stage = "awaiting_interaction", "link_decryption"
        size_bytes = _mb_to_bytes(details.get("size_mb"))
        progress = _progress(size_bytes, 0)
        progress["downloaded_bytes"] = None
        progress["percent"] = None
        interaction = _interaction(package_id, data)
    elif kind == "failed":
        title = details.get("name")
        state, stage = "failed", "link_resolution"
        progress = _progress(None, None)
        error = _error("link_resolution_failed", error or "Unknown error")
    else:
        title = details.get("name")
        total = _int(details.get("bytesTotal")) or 0
        loaded = _int(details.get("bytesLoaded")) or 0
        eta = _int(details.get("eta"))
        progress = _progress(total, loaded, eta)
        output_path = details.get("saveTo") or None
        if kind == "linkgrabber":
            stage = "link_collection"
            state = "failed" if error else "queued"
            progress["downloaded_bytes"] = None
            progress["percent"] = None
            progress["eta_seconds"] = None
        elif record.get("state"):
            # Haul and pyLoad report their own states instead of deriving them from bytes
            state, stage = record["state"], record["stage"]
        elif error:
            stage, state = "downloading", "failed"
        elif record.get("location") == "history":
            stage, state = "done", "completed"
        elif total > 0 and loaded >= total:
            stage, state = "extraction", "extracting"
        elif details.get("eta") is None:
            stage, state = "downloading", "paused"
        else:
            stage, state = "downloading", "downloading"
        if state == "completed":
            progress["eta_seconds"] = None
            if progress["total_bytes"]:
                progress["downloaded_bytes"] = progress["total_bytes"]
                progress["percent"] = 100.0
        if error:
            error = _error("download_failed", error)

    completed = state == "completed"
    return {
        "id": package_id,
        "title": origin.get("title") or title or package_id,
        "category": get_download_category_from_package_id(package_id, read_categories),
        "state": state,
        "stage": stage,
        "progress": progress,
        "interaction_required": interaction is not None,
        "interaction": interaction,
        "can_continue_automatically": (
            interaction["automatic_solving"] == "active"
            if interaction
            else state not in ("failed", "completed", "paused")
        ),
        "retryable": state == "failed" and bool(origin.get("release_id")),
        "import_ready": completed and bool(output_path),
        "output_path": output_path if completed or state != "failed" else None,
        "archive": {
            "is_archive": bool(record.get("is_archive")),
            "extracted": bool(record.get("extraction_ok")),
        }
        if kind == "downloader"
        else None,
        "error": error if state == "failed" else None,
        "release_id": origin.get("release_id"),
        "source": {"key": origin.get("source_key")}
        if origin.get("source_key")
        else None,
        "created_at": origin.get("created_at"),
    }


def downloads_snapshot(max_age=SNAPSHOT_TTL_SECONDS):
    """Native downloads and the providers unavailable during this read."""
    origins = get_all_origins()
    records, unread, read_at = package_snapshot(max_age=max_age)
    # A package in the downloader outweighs a failure Quasarr recorded under the
    # same ID, for example a retry whose links got through after an error
    in_downloader = {
        record.get("comment")
        for record in records
        if record.get("type") not in ("protected", "failed")
    }
    read_categories = download_categories_reader()
    downloads = []
    seen = set()
    protected = set()
    for record in records:
        if record.get("type") == "failed" and record.get("comment") in in_downloader:
            if not unread:
                retire_restored_failure(record["comment"])
            continue
        item = serialize_record(record, origins, read_categories)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        downloads.append(item)
        if record.get("type") == "protected":
            protected.add(item["id"])
    pending = _settle_pending(protected, seen - protected, read_at)
    for package_id in sorted(pending - seen):
        origin = origins.get(package_id)
        if origin:
            seen.add(package_id)
            downloads.append(
                initial_download(
                    package_id,
                    {},
                    {"title": origin.get("title")},
                    origin,
                    read_categories,
                )
            )
    if not unread:
        prune_origins(origins, seen)
    return downloads, unread


def list_downloads(max_age=SNAPSHOT_TTL_SECONDS):
    return downloads_snapshot(max_age=max_age)[0]


def initial_download(package_id, result, reference, origin, read_categories=None):
    """The download created by a grab, without another downloader read.

    A grab either stores the links for a CAPTCHA, records a failure, or hands
    the links to the downloader.
    """
    protected = shared_state.get_db("protected").retrieve(package_id)
    if protected:
        try:
            data = json.loads(protected)
        except (TypeError, ValueError):
            data = {}
        record = {
            "type": "protected",
            "package_id": package_id,
            "details": {
                "title": data.get("title"),
                "size_mb": data.get("size_mb"),
            },
            "data": data,
        }
    elif result.get("failed"):
        failed = shared_state.get_db("failed").retrieve(package_id)
        error = None
        if failed:
            try:
                data = json.loads(failed)
                if isinstance(data, str):
                    data = json.loads(data)
                error = data.get("error")
            except (TypeError, ValueError, AttributeError):
                error = None
        record = {
            "type": "failed",
            "comment": package_id,
            "details": {"name": result.get("title") or reference.get("title")},
            "error": error or "Unknown error",
        }
    else:
        record = {
            "type": "linkgrabber",
            "comment": package_id,
            "location": "queue",
            "details": {"name": result.get("title") or reference.get("title")},
        }
    return serialize_record(
        record, {package_id: origin} if origin else {}, read_categories
    )
