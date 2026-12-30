# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""Native Quasarr API (/api/v1).

A JSON API that describes Quasarr in its own terms: releases with stable
identifiers and untouched titles, and downloads with explicit lifecycle
states and interaction requirements. It runs next to the Newznab- and
SABnzbd-compatible API at /api and shares its search, download and package
logic. See https://github.com/rix1337/DDL-API and docs/native-api.md.
"""

import hashlib
import json
import re
import threading
import time
import traceback
from datetime import date, datetime, timezone

from bottle import HTTPError, HTTPResponse, request

from quasarr.api.native import downloads as native_downloads
from quasarr.api.native.releases import (
    InvalidReleaseId,
    decode_release_id,
    serialize_release,
    serialize_release_reference,
    with_readable_dates,
)
from quasarr.constants import (
    SEARCH_CAT_BOOKS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_FANOUT_DEADLINE_SECONDS,
)
from quasarr.downloads import download, generate_deterministic_package_id
from quasarr.downloads.backends import (
    any_ready,
    config,
    existing_submission,
    owner_for_delete,
    removal_pending,
    submission_ready,
)
from quasarr.downloads.packages import delete_package
from quasarr.downloads.packages.jd_status import is_quasarr_package
from quasarr.downloads.sources import get_sources as get_download_sources
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.auth import require_api_key
from quasarr.providers.hostname_issues import get_all_hostname_issues
from quasarr.providers.log import debug, error, info, warn
from quasarr.providers.myjd_api import (
    MYJDException,
    RequestTimeoutException,
    TokenExpiredException,
)
from quasarr.providers.notifications.outbox import discard_grab_notification
from quasarr.providers.shared_state import (
    connection_lost,
    reconnect_without_waiting,
)
from quasarr.providers.utils import (
    determine_category,
    extract_client_type,
    get_base_search_category_id,
    has_source_capability_for_category,
)
from quasarr.providers.version import get_version
from quasarr.search import get_search_results, search_categories
from quasarr.search.sources import get_sources
from quasarr.storage.categories import (
    download_category_exists,
    get_download_categories,
    get_search_categories,
)

API_PREFIX = "/api/v1"
DDL_API_VERSION = "1.0.0"
DEFAULT_RELEASE_LIMIT = 100
MAX_RELEASE_LIMIT = 1000
DEFAULT_DOWNLOAD_LIMIT = 500
MAX_DOWNLOAD_LIMIT = 1000
MAX_BATCH_IDS = 200

_IMDB_PATTERN = re.compile(r"^tt\d{5,12}$")
_ID_SEARCH_BASES = {SEARCH_CAT_MOVIES, SEARCH_CAT_SHOWS}
_PHRASE_SEARCH_BASES = {SEARCH_CAT_BOOKS, SEARCH_CAT_MUSIC}

_grab_locks = {}
_grab_locks_guard = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def _error_body(code, message, details=None):
    body = {"error": {"code": code, "message": message}}
    if details:
        body["error"]["details"] = details
    return body


def _json_response(body, status=200, headers=None):
    result = HTTPResponse(
        body=json.dumps(body, ensure_ascii=False),
        status=status,
        headers=headers or {},
    )
    result.content_type = "application/json; charset=utf-8"
    result.set_header("Cache-Control", "no-store")
    result.set_header("X-DDL-API-Version", DDL_API_VERSION)
    return result


def _empty_response(status, headers=None):
    result = HTTPResponse(status=status, headers=headers or {})
    result.set_header("Cache-Control", "no-store")
    result.set_header("X-DDL-API-Version", DDL_API_VERSION)
    return result


def _downloader_unavailable(backend=None):
    name = config.BACKENDS.get(
        backend or config.selected_backend(shared_state), "A downloader"
    )
    return ApiError(
        503, "downloader_unavailable", f"{name} is not connected to Quasarr"
    )


JDOWNLOADER_ERRORS = (MYJDException, RequestTimeoutException, TokenExpiredException)


def _fail_fast(func):
    """Answer 503 instead of waiting while JDownloader reconnects.

    Quasarr's reconnect loop would otherwise hold the request until
    JDownloader is back. Nothing keeps running after the answer.
    """

    def wrapper(*args, **kwargs):
        try:
            with reconnect_without_waiting():
                return func(*args, **kwargs)
        except JDOWNLOADER_ERRORS:
            raise _downloader_unavailable() from None

    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    return wrapper


def _endpoint(func):
    """Return JSON for results and ApiError, and never leak tracebacks."""

    def wrapper(*args, **kwargs):
        if request.query.get("apikey") or request.forms.get("apikey"):
            # Keys in URLs end up in proxy and access logs.
            return _json_response(
                _error_body(
                    "api_key_in_query",
                    "Send the API key in the X-Api-Key header, not in the URL",
                ),
                status=401,
            )
        try:
            result = func(*args, **kwargs)
        except ApiError as e:
            return _json_response(
                _error_body(e.code, e.message, e.details), status=e.status
            )
        except HTTPResponse:
            raise
        except Exception as e:
            error(
                translate(
                    "Native API request failed: {e} {format_exc}",
                    e=e,
                    format_exc=traceback.format_exc(),
                )
            )
            return _json_response(
                _error_body("internal_error", "Unexpected error in Quasarr"),
                status=500,
            )
        if isinstance(result, HTTPResponse):
            return result
        return _json_response(result)

    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    return wrapper


def is_native_path(path):
    return path == API_PREFIX or path.startswith(API_PREFIX + "/")


_STATUS_CODES = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    500: "internal_error",
}


def native_error_response(err):
    """JSON body for errors raised outside native handlers (auth, routing)."""
    status = err.status_code if isinstance(err, HTTPError) else 500
    code = _STATUS_CODES.get(status, "error")
    message = {
        401: "Missing API key",
        403: "Invalid API key",
        404: "Unknown endpoint",
        405: "Method not allowed",
    }.get(status, "Request failed")
    return _json_response(_error_body(code, message), status=status)


# -----------------------------------------------------------------------------
# Request parsing
# -----------------------------------------------------------------------------


def _query_int(name, default=None, minimum=None, maximum=None, clamp=False):
    raw = request.query.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ApiError(
            400, "invalid_parameter", f"'{name}' must be an integer", {"field": name}
        ) from None
    if minimum is not None and value < minimum:
        if clamp:
            return minimum
        raise ApiError(
            400,
            "invalid_parameter",
            f"'{name}' must be at least {minimum}",
            {"field": name},
        )
    if maximum is not None and value > maximum:
        value = maximum
    return value


def _query_list(name):
    values = []
    for raw in request.query.getall(name):
        values.extend(part.strip() for part in str(raw).split(",") if part.strip())
    return values


def _json_body():
    try:
        body = request.json
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Request body must be a JSON object")
    return body


def _utc_iso(value):
    """Issue timestamps are stored as local time without a zone."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _search_category_name(cat_id, categories):
    details = categories.get(cat_id) or categories.get(str(cat_id)) or {}
    return details.get("name")


def _search_ready(base_category):
    if base_category == SEARCH_CAT_MOVIES:
        from quasarr.providers.radarr_api import get_client

        return get_client(shared_state) is not None
    if base_category == SEARCH_CAT_SHOWS:
        from quasarr.providers.sonarr_api import get_client

        return get_client(shared_state) is not None
    return True


def _supported_categories_union():
    supported = set()
    for source in get_sources().values():
        supported.update(source.supported_categories)
    return supported


# -----------------------------------------------------------------------------
# Capabilities and health
# -----------------------------------------------------------------------------


def _category_descriptions():
    categories = get_search_categories()
    supported = _supported_categories_union()
    described = []
    for cat_id in sorted(categories, key=lambda value: int(value)):
        if not has_source_capability_for_category(cat_id, supported):
            continue
        base = get_base_search_category_id(cat_id) or int(cat_id)
        described.append(
            {
                "id": int(cat_id),
                "name": categories[cat_id].get("name"),
                "base_id": int(base),
                "search": {
                    "imdb_id": base in _ID_SEARCH_BASES,
                    "phrase": base in _PHRASE_SEARCH_BASES,
                    "recent": True,
                    "available": _search_ready(base),
                },
            }
        )
    return described


def _capabilities():
    return {
        "search": {
            "parameters": [
                "category",
                "imdb_id",
                "season",
                "episode",
                "absolute_episode",
                "air_date",
                "q",
                "offset",
                "limit",
            ],
            "id_types": ["imdb"],
            "recent_releases": True,
            "max_limit": MAX_RELEASE_LIMIT,
        },
        "releases": {"stable_ids": True, "details": True},
        "downloads": {
            "create": True,
            "idempotent_create": True,
            "remove": True,
            "batch_remove": True,
            "retry": True,
            "batch_read": True,
            "conditional_requests": True,
            "states": list(native_downloads.STATES),
        },
        "interactions": {
            "types": ["captcha"],
            "automatic_captcha_solving": native_downloads.automatic_solving_active(),
        },
    }


def _health():
    issues = get_all_hostname_issues() or {}
    downloader = config.selected_backend(shared_state) or "downloader"
    downloader_connected = submission_ready(shared_state)
    from quasarr.providers.radarr_api import get_client as radarr_client
    from quasarr.providers.sonarr_api import get_client as sonarr_client

    configured = {key.lower() for key in get_sources()}
    with_issues = sorted({key.lower() for key in issues} & configured)
    checks = {
        downloader: {"ok": downloader_connected},
        "sources": {
            # One broken source is normal; searching needs at least one.
            "ok": bool(configured) and len(with_issues) < len(configured),
            "configured": len(configured),
            "with_issues": with_issues,
        },
        "movie_search_metadata": {"ok": radarr_client(shared_state) is not None},
        "tv_search_metadata": {"ok": sonarr_client(shared_state) is not None},
        "automatic_captcha_solving": {
            "ok": True,
            "active": native_downloads.automatic_solving_active(),
        },
    }
    # Metadata checks only limit movie and TV search, which /categories
    # reports per category; they do not make Quasarr as a whole degraded.
    status = "ok"
    if not downloader_connected:
        status = "unavailable"
    elif not checks["sources"]["ok"]:
        status = "degraded"
    return {"status": status, "checks": checks}


# -----------------------------------------------------------------------------
# Releases
# -----------------------------------------------------------------------------


def _parse_search():
    known = get_search_categories()
    requested = _query_list("category")
    if not requested:
        raise ApiError(
            400,
            "invalid_parameter",
            "'category' is required (see GET /api/v1/categories)",
            {"field": "category"},
        )
    categories = []
    for raw in requested:
        try:
            cat_id = int(raw)
        except ValueError:
            cat_id = None
        if cat_id is None or (cat_id not in known and str(cat_id) not in known):
            raise ApiError(
                400,
                "unknown_category",
                f"Unknown search category '{raw}'",
                {"field": "category", "value": raw},
            )
        if cat_id not in categories:
            categories.append(cat_id)
    bases = {get_base_search_category_id(cat) or cat for cat in categories}

    imdb_id = (request.query.get("imdb_id") or "").strip() or None
    if imdb_id and not _IMDB_PATTERN.match(imdb_id):
        raise ApiError(
            400,
            "invalid_parameter",
            "'imdb_id' must look like tt1234567",
            {"field": "imdb_id"},
        )
    phrase = (request.query.get("q") or "").strip() or None
    season = _query_int("season", minimum=0)
    episode = _query_int("episode", minimum=0)
    absolute_episode = _query_int("absolute_episode", minimum=1)
    air_date = (request.query.get("air_date") or "").strip() or None

    if imdb_id and phrase:
        raise ApiError(
            400, "invalid_parameter", "Use either 'imdb_id' or 'q', not both"
        )
    if imdb_id and not bases <= _ID_SEARCH_BASES:
        raise ApiError(
            400,
            "unsupported_search",
            "IMDb searches are supported for movie and TV categories only",
            {"field": "imdb_id"},
        )
    if phrase and not bases <= _PHRASE_SEARCH_BASES:
        raise ApiError(
            400,
            "unsupported_search",
            "Phrase searches are supported for book and music categories only",
            {"field": "q"},
        )
    episodic = [season is not None, episode is not None, absolute_episode, air_date]
    if any(episodic) and not imdb_id:
        raise ApiError(
            400,
            "invalid_parameter",
            "Episode parameters require 'imdb_id'",
        )
    if absolute_episode and (season is not None or episode is not None or air_date):
        raise ApiError(
            400,
            "invalid_parameter",
            "'absolute_episode' cannot be combined with season, episode or air_date",
        )
    if air_date:
        if season is not None or episode is not None:
            raise ApiError(
                400,
                "invalid_parameter",
                "'air_date' cannot be combined with season or episode",
            )
        try:
            parsed = date.fromisoformat(air_date)
        except ValueError:
            raise ApiError(
                400,
                "invalid_parameter",
                "'air_date' must be YYYY-MM-DD",
                {"field": "air_date"},
            ) from None
        season, episode = parsed.year, f"{parsed.month:02d}/{parsed.day:02d}"
    if episode is not None and season is None:
        raise ApiError(
            400,
            "invalid_parameter",
            "'episode' requires 'season' (use 'absolute_episode' for absolute numbering)",
        )
    if absolute_episode:
        episode = absolute_episode

    return {
        "categories": categories,
        "imdb_id": imdb_id,
        "phrase": phrase,
        "season": season,
        "episode": episode,
        "absolute_episode": absolute_episode,
        "air_date": air_date,
        "offset": _query_int("offset", 0, minimum=0, clamp=True),
        "limit": _query_int(
            "limit",
            DEFAULT_RELEASE_LIMIT,
            minimum=1,
            maximum=MAX_RELEASE_LIMIT,
            clamp=True,
        ),
    }


def search_releases():
    query = _parse_search()
    request_from = request.headers.get("User-Agent") or ""
    deadline = time.time() + SEARCH_FANOUT_DEADLINE_SECONDS
    known = get_search_categories()
    for cat_id in query["categories"]:
        base = get_base_search_category_id(cat_id) or cat_id
        if not _search_ready(base):
            arr = "Radarr" if base == SEARCH_CAT_MOVIES else "Sonarr"
            raise ApiError(
                503,
                "search_unavailable",
                f"Searching category {cat_id} requires {arr} to be connected in Quasarr's settings",
                {"category": cat_id},
            )

    def runner(category_id, offset, limit):
        found = get_search_results(
            shared_state,
            request_from,
            category_id,
            imdb_id=query["imdb_id"] or "",
            search_phrase=query["phrase"] or "",
            season=query["season"],
            episode=query["episode"],
            offset=offset,
            limit=limit,
            deadline=deadline,
        )
        # Search results may be cached and shared; tag copies, not originals.
        return [{**release, "_native_category": category_id} for release in found]

    # One extra result tells whether another page exists without a total.
    found = search_categories(
        query["categories"], query["offset"], query["limit"] + 1, runner
    )
    has_more = len(found) > query["limit"]
    found = found[: query["limit"]]

    sources = get_sources()
    items = []
    for release in with_readable_dates(found):
        cat_id = release.get("_native_category")
        item = serialize_release(
            release,
            {"id": cat_id, "name": _search_category_name(cat_id, known)},
            sources,
        )
        if item is None:
            debug(translate("Skipping release without a usable release reference"))
            continue
        items.append(item)

    return {
        "items": items,
        "offset": query["offset"],
        "limit": query["limit"],
        "has_more": has_more,
        "complete": time.time() < deadline,
        "query": {
            "categories": query["categories"],
            "imdb_id": query["imdb_id"],
            "q": query["phrase"],
            "season": None if query["air_date"] else query["season"],
            "episode": None
            if query["air_date"] or query["absolute_episode"]
            else query["episode"],
            "absolute_episode": query["absolute_episode"],
            "air_date": query["air_date"],
        },
    }


def _decode_release(release_id):
    try:
        return decode_release_id(release_id)
    except InvalidReleaseId as e:
        raise ApiError(
            404, "release_not_found", str(e), {"release_id": release_id}
        ) from None


# -----------------------------------------------------------------------------
# Downloads
# -----------------------------------------------------------------------------


def _grab_lock(package_id):
    with _grab_locks_guard:
        lock = _grab_locks.get(package_id)
        if lock is None:
            lock = _grab_locks[package_id] = threading.RLock()
        return lock


def _require_downloader():
    if not submission_ready(shared_state):
        raise _downloader_unavailable()


def _require_owner(download_id, unread):
    """Only the downloader holding a download has to be reachable to change it."""
    if unread:
        owner = owner_for_delete(shared_state, download_id)
        if owner is None or owner in unread:
            raise _downloader_unavailable(owner)


def _blocked_by_jdownloader_only(download_id, unread):
    """Whether an offline JDownloader is asked about a download it does not have.

    Any download without a job elsewhere could be in JDownloader. While another
    downloader is selected, that must not block what only Quasarr has recorded,
    unless its links are just being sent somewhere.
    """
    return (
        "jdownloader" in unread
        and config.selected_backend(shared_state) in ("haul", "pyload")
        and owner_for_delete(shared_state, download_id) == "jdownloader"
        and existing_submission(shared_state, download_id) is None
        and native_downloads.only_in_quasarr(download_id)
    )


def _expected_package_id(reference, client_type, category):
    source_key = reference.get("source_key")
    identity = None
    source = get_download_sources().get((source_key or "").lower())
    getter = getattr(source, "get_package_identity", None) if source else None
    if getter:
        try:
            candidate = getter(reference["url"])
        except Exception:
            candidate = None
        if isinstance(candidate, str) and candidate.strip():
            identity = candidate
    return generate_deterministic_package_id(
        reference["title"], source_key, client_type, category, identity=identity
    )


def _find_download(package_id, max_age=native_downloads.SNAPSHOT_TTL_SECONDS):
    for item in native_downloads.list_downloads(max_age=max_age):
        if item["id"] == package_id:
            return item
    return None


def _run_grab(release_id, reference, category, request_from):
    """Start a download; returns (download, created)."""
    client_type = extract_client_type(request_from)
    expected_id = _expected_package_id(reference, client_type, category)
    with _grab_lock(expected_id):
        # One fresh snapshot answers both "does it exist?" and "what state is
        # it in?" and is reused by the next GET /downloads.
        items, unread = native_downloads.downloads_snapshot(max_age=0)
        if config.selected_backend(shared_state) in unread:
            # A stale list can't tell whether the download already exists
            raise _downloader_unavailable()
        existing = next((i for i in items if i["id"] == expected_id), None)
        if existing is not None:
            if removal_pending(shared_state, expected_id):
                raise ApiError(
                    503,
                    "removal_failed",
                    "The previous download is still being removed, try again later",
                    {"id": expected_id},
                )
            if existing.get("release_id") is None:
                # The links of a grab that answered 503 got through after all
                native_downloads.store_origin(
                    expected_id, release_id, reference, category, request_from
                )
                native_downloads.invalidate_snapshot()
                existing = _find_download(expected_id, max_age=0) or existing
            return existing, False
        info(
            translate(
                "Attempting download for <y>{title}</y>", title=reference["title"]
            )
        )
        result = download(
            shared_state,
            request_from,
            category,
            reference["title"],
            reference["url"],
            reference.get("size_mb") or 0,
            reference.get("password"),
            reference.get("imdb_id"),
            reference.get("source_key"),
            checked_package_id=expected_id,
        )
        package_id = result.get("package_id")
        if connection_lost():
            # The downloader dropped out, so the release itself didn't fail. If
            # the links got through anyway, the next grab finds the package.
            for table in ("failed", "protected"):
                shared_state.get_db(table).delete(package_id or expected_id)
            discard_grab_notification(package_id or expected_id)
            native_downloads.invalidate_snapshot()
            raise _downloader_unavailable()
        if result.get("transient"):
            # The downloader is reachable, so a removal that started after the
            # check above still holds the ID.
            native_downloads.invalidate_snapshot()
            for code in ("browser_busy", "site_busy"):
                if result.get(code):
                    raise ApiError(
                        503, code, str(result["reason"]), {"id": expected_id}
                    )
            raise ApiError(
                503,
                "removal_failed",
                "The previous download is still being removed, try again later",
                {"id": expected_id},
            )
        if not package_id:
            raise ApiError(
                502,
                "download_not_started",
                "Quasarr could not create a download for this release",
            )
        native_downloads.store_origin(
            package_id, release_id, reference, category, request_from
        )
        native_downloads.invalidate_snapshot()
        origin = native_downloads.get_origin(package_id)
        if package_id != expected_id:
            existing = _find_download(package_id, max_age=0)
            if existing is not None and not result.get("failed"):
                return existing, False
        if not result.get("failed"):
            native_downloads.mark_pending(package_id)
        if result.get("failed"):
            warn(
                translate(
                    "<y>{title}</y> added as failed package! See log for details.",
                    title=reference["title"],
                )
            )
        else:
            info(
                translate(
                    "<y>{title}</y> added successfully!", title=reference["title"]
                )
            )
        return (
            native_downloads.initial_download(package_id, result, reference, origin),
            True,
        )


def _download_category(body, request_from):
    category = body.get("download_category")
    if category is not None:
        if not isinstance(category, str) or not download_category_exists(category):
            raise ApiError(
                400,
                "unknown_category",
                f"Unknown download category '{category}'",
                {"field": "download_category"},
            )
        return category
    return determine_category(request_from, None)


def create_download():
    body = _json_body()
    release_id = body.get("release_id")
    if not isinstance(release_id, str) or not release_id:
        raise ApiError(
            400, "invalid_body", "'release_id' is required", {"field": "release_id"}
        )
    reference = _decode_release(release_id)
    request_from = request.headers.get("User-Agent") or ""
    category = _download_category(body, request_from)
    _require_downloader()
    item, created = _run_grab(release_id, reference, category, request_from)
    return _json_response(
        {"download": item, "created": created},
        status=201 if created else 200,
        headers={"Location": f"{API_PREFIX}/downloads/{item['id']}"},
    )


def _etag(body):
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return f'"{digest[:32]}"'


def _etag_matches(tag):
    header = request.headers.get("If-None-Match") or ""
    if header.strip() == "*":
        return True
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == tag:
            return True
    return False


def list_downloads():
    # Answered without the downloader too, from its last known state: a failed
    # queue request counts against the download client in Sonarr and Radarr.
    ids = set(_query_list("ids"))
    if len(ids) > MAX_BATCH_IDS:
        raise ApiError(
            400,
            "too_many_ids",
            f"At most {MAX_BATCH_IDS} ids per request",
            {"field": "ids"},
        )
    states = set(_query_list("state"))
    unknown_states = states - set(native_downloads.STATES)
    if unknown_states:
        raise ApiError(
            400,
            "invalid_parameter",
            f"Unknown state(s): {', '.join(sorted(unknown_states))}",
            {"field": "state"},
        )
    categories = set(_query_list("category"))
    offset = _query_int("offset", 0, minimum=0, clamp=True)
    limit = _query_int(
        "limit",
        DEFAULT_DOWNLOAD_LIMIT,
        minimum=1,
        maximum=MAX_DOWNLOAD_LIMIT,
        clamp=True,
    )

    items, unread = native_downloads.downloads_snapshot()
    if ids:
        items = [item for item in items if item["id"] in ids]
    if states:
        items = [item for item in items if item["state"] in states]
    if categories:
        items = [item for item in items if item["category"] in categories]

    body = {
        "items": items[offset : offset + limit],
        "total": len(items),
        "offset": offset,
        "limit": limit,
        "downloader_connected": not unread,
    }
    if ids:
        found = {item["id"] for item in items}
        body["missing_ids"] = sorted(ids - found)
    tag = _etag(body)
    if _etag_matches(tag):
        return _empty_response(304, {"ETag": tag})
    return _json_response(body, headers={"ETag": tag})


def _require_package_id(download_id):
    if not is_quasarr_package(download_id):
        raise ApiError(
            404, "download_not_found", "Unknown download", {"id": download_id}
        )


def get_download(download_id):
    _require_package_id(download_id)
    item = _find_download(download_id)
    if item is None:
        raise ApiError(
            404, "download_not_found", "Unknown download", {"id": download_id}
        )
    return {"download": item}


def _delete_data():
    value = request.query.get("delete_data")
    if value is None or value == "":
        return True
    if value.lower() in ("true", "1"):
        return True
    if value.lower() in ("false", "0"):
        return False
    raise ApiError(
        400,
        "invalid_parameter",
        "'delete_data' must be true or false",
        {"field": "delete_data"},
    )


def _remove(download_id, delete_data=True):
    _require_package_id(download_id)
    with _grab_lock(download_id):
        # A fresh read first: removing while the downloader is offline must
        # answer instead of waiting for it
        items, unread = native_downloads.downloads_snapshot(max_age=0)
        local_only = _blocked_by_jdownloader_only(download_id, unread)
        if not local_only:
            _require_owner(download_id, unread)
        if not any(item["id"] == download_id for item in items):
            return False
        removed = delete_package(
            shared_state,
            download_id,
            missing_ok=False,
            delete_files=delete_data,
        )
        if removed:
            native_downloads.clear_pending(download_id)
        else:
            # The downloader may finish this later. A failure kept for a retry
            # must not bring the download back then.
            native_downloads.retire_restored_failure(download_id)
        native_downloads.invalidate_snapshot()
        # Part of a download can survive its removal (a CAPTCHA being handed
        # to the downloader is in both), so only a fresh read tells
        items, unread = native_downloads.downloads_snapshot(max_age=0)
        still_there = any(item["id"] == download_id for item in items)
        if not local_only:
            _require_owner(download_id, unread)
        if still_there:
            raise ApiError(
                503,
                "removal_failed",
                "The download could not be removed, try again later",
                {"id": download_id},
            )
        native_downloads.delete_origin(download_id)
        native_downloads.clear_pending(download_id)
        return removed


def remove_download(download_id):
    delete_data = _delete_data()
    if not any_ready(shared_state):
        raise _downloader_unavailable()
    if not _remove(download_id, delete_data):
        raise ApiError(
            404, "download_not_found", "Unknown download", {"id": download_id}
        )
    return _empty_response(204)


def remove_downloads():
    delete_data = _delete_data()
    if not any_ready(shared_state):
        raise _downloader_unavailable()
    ids = _query_list("ids")
    if not ids:
        raise ApiError(400, "invalid_parameter", "'ids' is required", {"field": "ids"})
    if len(ids) > MAX_BATCH_IDS:
        raise ApiError(
            400,
            "too_many_ids",
            f"At most {MAX_BATCH_IDS} ids per request",
            {"field": "ids"},
        )
    results = []
    for download_id in dict.fromkeys(ids):
        try:
            removed = _remove(download_id, delete_data)
            results.append(
                {
                    "id": download_id,
                    "removed": removed,
                    "error": None
                    if removed
                    else _error_body("download_not_found", "Unknown download")["error"],
                }
            )
        except ApiError as e:
            results.append(
                {
                    "id": download_id,
                    "removed": False,
                    "error": {"code": e.code, "message": e.message},
                }
            )
    status = 200 if all(result["removed"] for result in results) else 207
    return _json_response({"results": results}, status=status)


def retry_download(download_id):
    _require_package_id(download_id)
    _require_downloader()
    # Checking the state and replacing the download happen under one lock, so
    # two retries cannot both delete and re-grab
    with _grab_lock(download_id):
        items, unread = native_downloads.downloads_snapshot(max_age=0)
        if not _blocked_by_jdownloader_only(download_id, unread):
            _require_owner(download_id, unread)
        item = next((i for i in items if i["id"] == download_id), None)
        if item is None:
            raise ApiError(
                404, "download_not_found", "Unknown download", {"id": download_id}
            )
        if item["state"] != "failed":
            if removal_pending(shared_state, download_id):
                raise ApiError(
                    503,
                    "removal_failed",
                    "The previous download is still being removed, try again later",
                    {"id": download_id},
                )
            raise ApiError(
                409,
                "not_retryable",
                f"Only failed downloads can be retried (state is '{item['state']}')",
                {"state": item["state"]},
            )
        origin = native_downloads.get_origin(download_id) or {}
        release_id = origin.get("release_id")
        if not release_id:
            raise ApiError(
                409,
                "not_retryable",
                "This download was not created through the native API, so its release is unknown",
            )
        reference = _decode_release(release_id)
        category = origin.get("category") or item["category"]
        # The package ID depends on the client that grabbed the release; reuse
        # it so the retried download keeps its identity.
        request_from = origin.get("client") or ""
        failed_record = shared_state.get_db("failed").retrieve(download_id)
        downloader = config.selected_backend(shared_state)

        def keep_failed(raw):
            """Keep the download visible and retryable instead of losing it."""
            if not native_downloads.get_origin(download_id):
                native_downloads.store_origin(
                    download_id, release_id, reference, category, origin.get("client")
                )
            if not shared_state.get_db("failed").retrieve(download_id):
                reason = (item.get("error") or {}).get("message") or "Retry failed"
                native_downloads.restore_failure(
                    download_id, raw, reference["title"], reason, downloader
                )
                native_downloads.invalidate_snapshot()

        removed = delete_package(
            shared_state,
            download_id,
            missing_ok=True,
        )
        native_downloads.invalidate_snapshot()
        native_downloads.clear_pending(download_id)
        if not removed:
            # Haul and pyLoad finish the removal later, which takes the failed
            # job away. It may even be done by now.
            if (
                removal_pending(shared_state, download_id)
                or _find_download(download_id, max_age=0) is None
            ):
                keep_failed(failed_record)
            raise ApiError(
                503,
                "removal_failed",
                "The failed download could not be replaced, try again later",
                {"id": download_id},
            )
        info(translate("Retrying download <y>{title}</y>", title=reference["title"]))
        try:
            new_item, _ = _run_grab(release_id, reference, category, request_from)
        except Exception:
            keep_failed(failed_record)
            raise
    return _json_response({"download": new_item}, status=202)


# -----------------------------------------------------------------------------
# Routes
# -----------------------------------------------------------------------------


def setup_native_routes(app):
    known_routes = []

    def route(method, path, callback):
        pattern = re.sub(r"<[^>]+>", "[^/]+", re.escape(API_PREFIX + path))
        known_routes.append((re.compile(pattern), method))
        app.route(
            API_PREFIX + path,
            method=method,
            callback=require_api_key(_endpoint(callback)),
        )

    def root():
        return {
            "api": "ddl",
            "api_version": DDL_API_VERSION,
            "server": {"name": "Quasarr", "version": get_version()},
            "capabilities": _capabilities(),
            "extensions": ["sources"],
        }

    def health():
        return _health()

    def categories():
        return {
            "search": _category_descriptions(),
            "download": get_download_categories(),
        }

    def sources():
        issues = get_all_hostname_issues() or {}
        items = []
        for key, source in sorted(get_sources().items()):
            issue = issues.get(key) or issues.get(key.lower())
            items.append(
                {
                    "key": key.lower(),
                    "language": getattr(source, "language", None),
                    "categories": sorted(source.supported_categories),
                    "search": {
                        "imdb_id": bool(getattr(source, "supports_imdb", False)),
                        "phrase": bool(getattr(source, "supports_phrase", False)),
                        "absolute_episode": bool(
                            getattr(source, "supports_absolute_numbering", False)
                        ),
                        "air_date": bool(
                            getattr(source, "supports_date_numbering", False)
                        ),
                    },
                    "requires_login": bool(getattr(source, "requires_login", False)),
                    "issue": {
                        "operation": issue.get("operation"),
                        "since": _utc_iso(issue.get("timestamp")),
                    }
                    if isinstance(issue, dict)
                    else None,
                }
            )
        return {"items": items}

    def release_details(release_id):
        reference = _decode_release(release_id)
        return {
            "release": serialize_release_reference(release_id, reference, get_sources())
        }

    route("GET", "", root)
    route("GET", "/", root)
    route("GET", "/health", health)
    route("GET", "/categories", categories)
    route("GET", "/sources", sources)
    route("GET", "/releases", search_releases)
    route("GET", "/releases/<release_id>", release_details)
    route("POST", "/downloads", _fail_fast(create_download))
    route("GET", "/downloads", list_downloads)
    route("DELETE", "/downloads", _fail_fast(remove_downloads))
    route("GET", "/downloads/<download_id>", get_download)
    route("DELETE", "/downloads/<download_id>", _fail_fast(remove_download))
    route("POST", "/downloads/<download_id>/retry", _fail_fast(retry_download))

    # Unknown paths and methods below /api/v1 still answer in JSON with the
    # API key enforced, so clients get one error format and nothing leaks.
    def unknown(path=None):
        allowed = sorted(
            method
            for pattern, method in known_routes
            if pattern.fullmatch(request.path)
        )
        if allowed:
            raise ApiError(
                405,
                "method_not_allowed",
                "Method not allowed",
                {"allowed": allowed},
            )
        raise ApiError(404, "not_found", "Unknown endpoint")

    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        app.route(
            API_PREFIX + "/<path:path>",
            method=method,
            callback=require_api_key(_endpoint(unknown)),
        )

    previous_handlers = dict(app.error_handler)

    def handle(status):
        fallback = previous_handlers.get(status)

        def handler(err):
            if is_native_path(request.path):
                return native_error_response(err)
            if fallback:
                return fallback(err)
            return app.default_error_handler(err)

        return handler

    for status in (400, 401, 403, 404, 405, 500):
        app.error_handler[status] = handle(status)
