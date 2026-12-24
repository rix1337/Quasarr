# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import hashlib
import json

from quasarr.constants import (
    AUTO_DECRYPT_PATTERNS,
    CLIENT_DOWNLOAD_CATEGORY_FALLBACK_MAP,
    LINK_PROTECTION_NAMES,
    PROTECTED_PATTERNS,
)
from quasarr.downloads.backends import contains
from quasarr.downloads.linkcrypters.hide import decrypt_links_if_hide
from quasarr.downloads.mirror_filters import filter_final_download_urls, mirror_allowed
from quasarr.downloads.sources import get_sources as get_download_sources
from quasarr.i18n import LogMessage, translate
from quasarr.providers.hostname_issues import (
    BrowserBusyError,
    clear_hostname_issue,
    mark_hostname_issue,
)
from quasarr.providers.log import error, info, warn
from quasarr.providers.notifications import (
    send_notification,
    send_tracked_notification,
    update_release_notification,
)
from quasarr.providers.notifications.helpers.notification_types import NotificationType
from quasarr.providers.shared_state import connection_lost
from quasarr.providers.solver_transport import browser_was_busy, track_browser_busy
from quasarr.providers.statistics import StatsHelper
from quasarr.providers.utils import (
    download_package,
    extract_client_type,
    filter_offline_links,
    is_filecrypt_ban_page,
    normalize_download_title,
)
from quasarr.storage.categories import (
    download_category_exists,
    get_download_category_from_package_id,
    get_download_category_mirrors,
)

# =============================================================================
# DETERMINISTIC PACKAGE ID GENERATION
# =============================================================================


def generate_deterministic_package_id(
    title, source_key, client_type, download_category, identity=None
):
    """
    Generate a deterministic package ID from title, source, and client type.

    The same title, source, client, category, and optional source identity produce
    the same package_id, allowing clients to reliably blocklist erroneous releases.

    Args:
        title: Release title (e.g., "Movie.Name.2024.1080p.BluRay")
        source_key: Source identifier/hostname shorthand
        client_type: Client type without version (e.g., "radarr", "sonarr", "magazarr")
        download_category: Optional download category override
            (e.g., "movies", "tv", "docs")
        identity: Optional stable source identity; omitted for legacy releases

    Returns:
        Deterministic package ID in format: Quasarr_{download_category}_{hash32}
    """
    # Normalize inputs for consistency
    normalized_title = title.strip()
    normalized_source = source_key.lower().strip() if source_key else "unknown"
    normalized_client = client_type.lower().strip() if client_type else "unknown"

    # Determine download category
    if download_category and download_category_exists(download_category):
        final_download_category = download_category
    else:
        # Fallback to client type mapping
        final_download_category = CLIENT_DOWNLOAD_CATEGORY_FALLBACK_MAP.get(
            normalized_client, "tv"
        )

    # Create deterministic hash from combination using SHA256
    normalized_identity = str(identity).strip() if identity else ""
    hash_input = f"{normalized_title}|{normalized_source}|{normalized_client}"
    if normalized_identity:
        hash_input += f"|{normalized_identity}"
    hash_bytes = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()

    # Use first 32 characters for good collision resistance (128-bit)
    return f"Quasarr_{final_download_category}_{hash_bytes[:32]}"


# =============================================================================
# LINK CLASSIFICATION
# =============================================================================


def detect_crypter(url):
    """Returns (crypter_name, 'auto'|'protected') or (None, None)."""
    for name, pattern in AUTO_DECRYPT_PATTERNS.items():
        if pattern.search(url):
            return name, "auto"
    for name, pattern in PROTECTED_PATTERNS.items():
        if pattern.search(url):
            return name, "protected"
    return None, None


def _drop_disabled_crypters(shared_state, classified, title):
    """Drop auto and protected links whose crypter is switched off.

    Returns the classified links and the display names that were skipped.
    """
    enabled = shared_state.values.get("crypters_enabled") or {}
    disabled = {key for key, is_on in enabled.items() if not is_on}
    if not disabled:
        return classified, []

    dropped = {}
    for bucket in ("auto", "protected"):
        kept = []
        for link in classified[bucket]:
            key = detect_crypter(link[0])[0]
            if key in disabled:
                dropped[key] = dropped.get(key, 0) + 1
            else:
                kept.append(link)
        classified[bucket] = kept

    for key, count in dropped.items():
        info(
            translate(
                "{link_protection_names} is turned off, skipping <r>{count}</r> link(s) for {title}",
                link_protection_names=LINK_PROTECTION_NAMES[key],
                count=count,
                title=title,
            )
        )
    return classified, [LINK_PROTECTION_NAMES[key] for key in dropped]


def classify_links(links):
    """
    Classify links into direct/auto/protected categories.
    Direct = anything that's not a known crypter or junkies link.
    Mirror names from source are preserved.
    """
    classified = {"direct": [], "auto": [], "protected": []}

    for link in links:
        url = link[0]
        mirror = link[1] if len(link) > 1 else ""

        if isinstance(mirror, str) and mirror.lower() == "junkies":
            classified["protected"].append(link)
            continue

        crypter, crypter_type = detect_crypter(url)
        if crypter_type == "auto":
            classified["auto"].append(link)
        elif crypter_type == "protected":
            classified["protected"].append(link)
        else:
            # Not a known crypter = direct hoster link
            classified["direct"].append(link)

    return classified


# =============================================================================
# LINK PROCESSING
# =============================================================================


def _persist_failed_package(
    shared_state, title, package_id, reason, remove_protected=False
):
    if remove_protected:
        try:
            shared_state.get_db("protected").delete(package_id)
        except Exception as e:
            info(
                translate(
                    'Error removing protected package "{package_id}" before fail: {e}',
                    package_id=package_id,
                    e=e,
                )
            )
    fail(title, package_id, shared_state, reason=reason)
    return {"success": False, "persisted_failure": True, "reason": reason}


def _get_protected_release(shared_state, package_id):
    try:
        raw_data = shared_state.get_db("protected").retrieve(package_id)
        data = json.loads(raw_data) if raw_data else None
    except Exception as e:
        info(
            translate(
                'Error reading protected package "{package_id}" for notification: {e}',
                package_id=package_id,
                e=e,
            )
        )
        return None
    return data if isinstance(data, dict) else None


def _delete_protected_package(shared_state, package_id):
    try:
        shared_state.get_db("protected").delete(package_id)
    except Exception as e:
        info(
            translate(
                'Error removing protected package "{package_id}": {e}',
                package_id=package_id,
                e=e,
            )
        )


def _format_mirror_token_list(tokens):
    cleaned = [str(token) for token in sorted(tokens) if token]
    return ", ".join(cleaned) if cleaned else "unknown"


def _not_submitted(title, result):
    """The grab never started: no failed release, and no ID to track."""
    return {
        "success": False,
        "transient": True,
        "package_id": None,
        "title": title,
        "reason": result["reason"],
    }


def _browser_busy(title, busy):
    """The release was never opened, so it did not fail and can be grabbed again."""
    return {**_not_submitted(title, {"reason": busy.reason}), "browser_busy": True}


def submit_final_download_urls(
    shared_state,
    urls,
    title,
    password,
    package_id,
    remove_protected=False,
    notification_details=None,
    archive_password=None,
):
    """
    Final mirror whitelist check before sending direct HTTP links to the downloader.
    """
    protected_release = None
    if remove_protected:
        protected_release = _get_protected_release(shared_state, package_id) or {
            "title": title
        }
    category = get_download_category_from_package_id(package_id)
    mirrors = get_download_category_mirrors(category, lowercase=True)
    filtered = filter_final_download_urls(urls, mirrors)
    final_urls = filtered["urls"]
    dropped = filtered["dropped"]

    if mirrors and dropped:
        info(
            translate(
                'Final mirror-whitelist check kept <g>{count}</g> of <y>{count_2}</y> links for "{title}" in category "{category}" (allowed: {allowed}, dropped: {dropped})',
                count=len(final_urls),
                count_2=len(urls),
                title=title,
                category=category,
                allowed=_format_mirror_token_list(filtered["allowed_tokens"]),
                dropped=_format_mirror_token_list({item["token"] for item in dropped}),
            )
        )

    if mirrors and not final_urls:
        reason = LogMessage(
            'All final download links were rejected by the mirror-whitelist for category "{category}". Allowed mirrors: {allowed}. Received mirrors: {received}.',
            category=category,
            allowed=_format_mirror_token_list(filtered["allowed_tokens"]),
            received=_format_mirror_token_list({item["token"] for item in dropped}),
        )
        result = _persist_failed_package(
            shared_state,
            title,
            package_id,
            reason,
            remove_protected=remove_protected,
        )
        if protected_release:
            update_release_notification(
                shared_state,
                protected_release,
                NotificationType.FAILED,
                details={"reason": reason},
            )
        return result

    info(
        translate(
            "Sending {count} direct download links for {title}",
            count=len(final_urls),
            title=title,
        )
    )
    # A release can need one password for its links and another for its archives.
    download_password = password
    if protected_release and protected_release.get("archive_password"):
        download_password = protected_release.get("password")
        archive_password = protected_release["archive_password"]
    submission = download_package(
        final_urls,
        title,
        archive_password or password,
        package_id,
        shared_state,
        download_password=download_password,
    )
    if submission:
        if remove_protected:
            _delete_protected_package(shared_state, package_id)
            if protected_release:
                update_release_notification(
                    shared_state,
                    protected_release,
                    NotificationType.SOLVED,
                    details=notification_details,
                )
        return {"success": True, "links": final_urls}
    result = {
        "success": False,
        "reason": getattr(submission, "reason", "")
        or LogMessage(
            "Failed to add {count} links to linkgrabber", count=len(final_urls)
        ),
    }
    if getattr(submission, "transient", False):
        result["transient"] = True
    return result


def handle_direct_links(
    shared_state, links, title, password, package_id, archive_password=None
):
    """Send direct hoster links to the downloader."""
    urls = [link[0] for link in links]
    result = submit_final_download_urls(
        shared_state,
        urls,
        title,
        password,
        package_id,
        archive_password=archive_password,
    )
    if result["success"]:
        StatsHelper(shared_state).increment_package_with_links(result["links"])
        return {"success": True}
    return result


def handle_auto_decrypt_links(
    shared_state, links, title, password, package_id, archive_password=None
):
    """Decrypt hide.cx links and send to the downloader."""
    result = decrypt_links_if_hide(shared_state, links)

    if result.get("status") != "success":
        failure = {
            "success": False,
            "reason": result.get("reason") or LogMessage("Auto-decrypt failed"),
        }
        if result.get("terminal"):
            failure["terminal"] = True
        return failure

    decrypted_urls = result.get("results", [])
    if not decrypted_urls:
        return {"success": False, "reason": LogMessage("No links decrypted")}

    info(
        translate(
            "Decrypted <g>{count}</g> download links for {title}",
            count=len(decrypted_urls),
            title=title,
        )
    )

    submit_result = submit_final_download_urls(
        shared_state,
        decrypted_urls,
        title,
        password,
        package_id,
        archive_password=archive_password,
    )
    if submit_result["success"]:
        StatsHelper(shared_state).increment_package_with_links(submit_result["links"])
        return {"success": True}
    return submit_result


def store_protected_links(
    shared_state,
    links,
    title,
    password,
    package_id,
    size_mb=None,
    original_url=None,
    imdb_id=None,
    notifications=None,
    archive_password=None,
    source=None,
    source_data=None,
):
    """Store protected links for CAPTCHA UI."""
    blob_data = {
        "title": title,
        "links": links,
        "password": password,
        "size_mb": size_mb,
    }
    if source:
        blob_data["source"] = source
    if source_data:
        blob_data["source_data"] = source_data
    if archive_password:
        blob_data["archive_password"] = archive_password
    if original_url:
        blob_data["original_url"] = original_url
    if imdb_id:
        blob_data["imdb_id"] = imdb_id
    if notifications:
        blob_data["notifications"] = notifications

    shared_state.values["database"]("protected").update_store(
        package_id, json.dumps(blob_data)
    )
    info(
        translate(
            'CAPTCHA-Solution required for <b>{title}</b> at: "{external_address}/captcha"',
            title=title,
            external_address=shared_state.values["external_address"],
        )
    )
    return {"success": True}


def process_links(
    shared_state,
    source_result,
    title,
    password,
    package_id,
    imdb_id,
    source_url,
    size_mb,
    label,
    source_key=None,
):
    """
    Central link processor with priority: direct → auto-decrypt → protected.
    If ANY direct links exist, use them and ignore crypted fallbacks.
    """
    if not source_result:
        return fail(
            title,
            package_id,
            shared_state,
            reason=LogMessage(
                'Source returned no data for "{title}" on {label} - "{source_url}"',
                title=title,
                label=label,
                source_url=source_url,
            ),
        )

    links = source_result.get("links", [])
    password = source_result.get("password") or password
    imdb_id = imdb_id or source_result.get("imdb_id")
    title = normalize_download_title(source_result.get("title") or title)

    if source_result.get("terminal") and source_result.get("error"):
        return fail(title, package_id, shared_state, reason=source_result["error"])

    if not links:
        return fail(
            title,
            package_id,
            shared_state,
            reason=LogMessage(
                'No links found for "{title}" on {label} - "{source_url}"',
                title=title,
                label=label,
                source_url=source_url,
            ),
        )

    # Filter out 404 links
    valid_links = [link for link in links if "/404.html" not in link[0]]
    if not valid_links:
        reason = LogMessage(
            'All links of "{title}" on {label} lead to a 404 page - "{source_url}"',
            title=title,
            label=label,
            source_url=source_url,
        )
        if any(is_filecrypt_ban_page(link[0]) for link in links):
            reason = LogMessage(
                'filecrypt banned the IP for now, so "{title}" on {label} cannot be opened - "{source_url}"',
                title=title,
                label=label,
                source_url=source_url,
            )
        return fail(title, package_id, shared_state, reason=reason)
    links = valid_links

    # Filter out verifiably offline links
    links = filter_offline_links(links, shared_state=shared_state, log_func=info)
    if not links:
        return fail(
            title,
            package_id,
            shared_state,
            reason=LogMessage(
                'All verifiable links are offline for "{title}" on {label} - "{source_url}"',
                title=title,
                label=label,
                source_url=source_url,
            ),
        )

    if source_result.get("protected") is True:
        classified = {"direct": [], "auto": [], "protected": links}
    else:
        classified = classify_links(links)
    classified, skipped_protections = _drop_disabled_crypters(
        shared_state, classified, title
    )

    # PRIORITY 1: Direct hoster links
    if classified["direct"]:
        info(
            translate(
                "Found <g>{count}</g> direct hoster links for {title}",
                count=len(classified["direct"]),
                title=title,
            )
        )
        result = handle_direct_links(
            shared_state,
            classified["direct"],
            title,
            password,
            package_id,
            source_result.get("archive_password"),
        )
        if result["success"]:
            send_notification(
                shared_state,
                title=title,
                case=NotificationType.UNPROTECTED,
                imdb_id=imdb_id,
                source=source_url,
            )
            return {"success": True, "title": title}
        if result.get("persisted_failure"):
            return {"success": True, "title": title, "failed": True}
        if result.get("transient"):
            return _not_submitted(title, result)
        return fail(title, package_id, shared_state, reason=result.get("reason"))

    # PRIORITY 2: Auto-decryptable (hide.cx)
    if classified["auto"]:
        info(
            translate(
                "Found <g>{count}</g> auto-decryptable links for {title}",
                count=len(classified["auto"]),
                title=title,
            )
        )
        result = handle_auto_decrypt_links(
            shared_state,
            classified["auto"],
            title,
            password,
            package_id,
            source_result.get("archive_password"),
        )
        if result["success"]:
            send_notification(
                shared_state,
                title=title,
                case=NotificationType.UNPROTECTED,
                imdb_id=imdb_id,
                source=source_url,
            )
            return {"success": True, "title": title}
        if result.get("persisted_failure"):
            return {"success": True, "title": title, "failed": True}
        if result.get("transient"):
            return _not_submitted(title, result)
        if result.get("terminal") or connection_lost():
            return fail(title, package_id, shared_state, reason=result.get("reason"))
        info(
            translate(
                "Auto-decrypt failed for {title}, falling back to manual CAPTCHA...",
                title=title,
            )
        )
        classified["protected"].extend(classified["auto"])

    # PRIORITY 3: Protected (filecrypt, tolink, keeplinks, junkies)
    if classified["protected"]:
        info(
            translate(
                "Found <g>{count}</g> protected links for {title}",
                count=len(classified["protected"]),
                title=title,
            )
        )
        notification_references = send_tracked_notification(
            shared_state,
            title=title,
            case=NotificationType.CAPTCHA,
            imdb_id=imdb_id,
            source=source_url,
        )
        store_protected_links(
            shared_state,
            classified["protected"],
            title,
            password,
            package_id,
            size_mb=size_mb,
            original_url=source_url,
            imdb_id=imdb_id,
            notifications=notification_references,
            archive_password=source_result.get("archive_password"),
            source=source_key,
            source_data=source_result.get("source_data"),
        )
        return {"success": True, "title": title}

    reason = LogMessage(
        'No usable links found for {title} on {label} - "{source_url}"',
        title=title,
        label=label,
        source_url=source_url,
    )
    if skipped_protections:
        reason = LogMessage(
            "No usable links for {title} on {label}: {crypters} turned off in settings",
            title=title,
            label=label,
            crypters=", ".join(skipped_protections),
        )
    return fail(title, package_id, shared_state, reason=reason)


# =============================================================================
# MAIN ENTRY POINT
# =============================================================================


def package_id_exists(shared_state, package_id):
    # DB checks
    if shared_state.get_db("protected").retrieve(package_id):
        return True
    if shared_state.get_db("failed").retrieve(package_id):
        return True

    return contains(shared_state, package_id)


@track_browser_busy()
def download(
    shared_state,
    request_from,
    download_category,
    title,
    url,
    size_mb,
    password,
    imdb_id,
    source_key,
    checked_package_id=None,
):
    """
    Main download entry point.

    Args:
        shared_state: Application shared state
        request_from: User-Agent string (e.g., "Radarr/6.0.4.10291")
        download_category: Download category (e.g., "movies", "tv", "docs")
        title: Release title
        url: Source URL
        size_mb: Size in MB
        password: Archive password
        imdb_id: IMDb ID (optional)
        source_key: Hostname shorthand from search. If not provided,
                    will be derived from URL matching against configured hostnames.
        checked_package_id: Package ID the caller already confirmed does not
                    exist yet; skips the repeated duplicate lookup if the
                    package ID generated here is the same.

    Returns:
        Dict with "package_id" and "success". A release that failed is stored and
        has "failed" set. If the downloader could not take the links for now, or
        the browser was too busy to open the release,
        "transient" is set, "package_id" is None and nothing is stored.
    """
    package_id = None
    package_identity = None
    package_identity_source_key = None
    try:
        if imdb_id and imdb_id.lower() == "none":
            imdb_id = None

        title = normalize_download_title(title)
        config = shared_state.values["config"]("Hostnames")

        # Extract client type (without version) for deterministic hashing
        client_type = extract_client_type(request_from)

        # Find matching source - all getters have unified signature
        source_result = None
        label = None
        detected_source_key = None
        # sites that own the URL but returned no links
        empty_sources = []

        mirrors = get_download_category_mirrors(download_category, lowercase=True)
        download_sources = get_download_sources()

        normalized_source_key = None
        if source_key and isinstance(source_key, str):
            normalized_source_key = source_key.lower().strip()

        source_candidates = []
        if normalized_source_key and normalized_source_key in download_sources:
            source_candidates.append(
                (normalized_source_key, download_sources[normalized_source_key], True)
            )

        for key, source in download_sources.items():
            if normalized_source_key and key == normalized_source_key:
                continue
            source_candidates.append((key, source, False))

        for key, source, from_source_key in source_candidates:
            hostname = getattr(source, "custom_hostname", None) or config.get(key)
            if not from_source_key and not (
                hostname and hostname.lower() in url.lower()
            ):
                continue

            if package_identity is None:
                identity_getter = getattr(source, "get_package_identity", None)
                if identity_getter:
                    try:
                        candidate_identity = identity_getter(url)
                    except Exception:
                        candidate_identity = None
                    if (
                        isinstance(candidate_identity, str)
                        and candidate_identity.strip()
                    ):
                        package_identity = candidate_identity
                        package_identity_source_key = key

            try:
                # Mirrors are download-category-driven and passed to each source getter.
                candidate_result = source.get_download_links(
                    shared_state, url, mirrors, title, password
                )
                if candidate_result and (
                    candidate_result.get("links") or candidate_result.get("terminal")
                ):
                    clear_hostname_issue(key)
                    source_result = candidate_result
                    label = key.upper()
                    detected_source_key = key
                    break
                empty_sources.append(key.upper())
            except Exception as e:
                info(
                    translate(
                        "Error getting download links from {key}: {e}",
                        key=key.upper(),
                        e=e,
                    )
                )
                if not from_source_key or (
                    hostname and hostname.lower() in url.lower()
                ):
                    mark_hostname_issue(key, "download", e)

        # No source matched - check if URL is a known crypter directly
        if source_result is None:
            crypter, crypter_type = detect_crypter(url)
            if crypter_type:
                # For direct crypter URLs, we only know the crypter type, not the
                # hoster inside, unless the site always uses one hoster.
                site = download_sources.get(normalized_source_key)
                only_mirror = getattr(site, "only_mirror", None)
                if only_mirror and not mirror_allowed(only_mirror, mirrors):
                    source_result = {
                        "links": [],
                        "error": LogMessage(
                            '{source} only offers {mirror}, which the mirror-whitelist of category "{category}" does not allow',
                            source=normalized_source_key.upper(),
                            mirror=only_mirror,
                            category=download_category,
                        ),
                        "terminal": True,
                    }
                else:
                    source_result = {"links": [[url, only_mirror or crypter]]}
                    if normalized_source_key == "fx":
                        from quasarr.search.sources.templates.fx import (
                            download_passwords,
                        )

                        source_result.update(
                            download_passwords(config.get("fx"), password)
                        )
                label = crypter.upper()
                detected_source_key = crypter

        # Use provided source_key if available, otherwise use detected one
        # This ensures we use the authoritative source from the search results
        final_source_key = (
            source_key or detected_source_key or package_identity_source_key
        )

        # Generate DETERMINISTIC package_id
        package_id = generate_deterministic_package_id(
            title,
            final_source_key,
            client_type,
            download_category,
            identity=package_identity,
        )

        # Skip Download if package_id already exists
        if package_id != checked_package_id and package_id_exists(
            shared_state, package_id
        ):
            warn(
                translate(
                    "Package {package_id} already exists. Skipping download!",
                    package_id=package_id,
                )
            )
            return {"success": True, "package_id": package_id, "title": title}

        if source_result is None:
            if busy := browser_was_busy():
                return _browser_busy(title, busy)
            reason = LogMessage(
                'Could not find matching source for "{title}" - "{url}"',
                title=title,
                url=url,
            )
            if empty_sources:
                reason = LogMessage(
                    'No download links found for "{title}" on {sources} - "{url}"',
                    title=title,
                    sources=", ".join(empty_sources),
                    url=url,
                )
            result = fail(title, package_id, shared_state, reason=reason)
            return {"package_id": package_id, **result}

        result = process_links(
            shared_state,
            source_result,
            title,
            password,
            package_id,
            imdb_id,
            url,
            size_mb,
            label,
            source_key=detected_source_key,
        )
        return {"package_id": package_id, **result}

    except Exception as e:
        if isinstance(e, BrowserBusyError):
            return _browser_busy(title, e)
        error(
            translate('Unexpected error downloading "{title}": {e}', title=title, e=e)
        )
        if not package_id:
            # Fallback generation if we crashed early
            try:
                client_type = extract_client_type(request_from)
            except Exception:
                client_type = "unknown"

            final_source_key = source_key or package_identity_source_key or "unknown"

            package_id = generate_deterministic_package_id(
                title,
                final_source_key,
                client_type,
                download_category,
                identity=package_identity,
            )

        result = fail(
            title,
            package_id,
            shared_state,
            reason=LogMessage("Unexpected error: {e}", e=e),
        )
        return {"package_id": package_id, **result}


def _failure_description(reason):
    # Some failures also arrive as plain text from the browser or a stored package.
    if isinstance(reason, LogMessage):
        return reason.localized
    match reason:
        case "Episode not present in link container":
            return translate("Episode not present in link container")
        case "Package is offline (0 files online)":
            return translate("Package is offline (0 files online)")
        case (
            "Too many failed attempts by SponsorsHelper"
            | "Too many failed attempts by QuasarrCompanion"
        ):
            return translate("Automatic CAPTCHA solving reached its retry limit.")
        case "Unknown error":
            return translate("Unknown error")
        case _:
            return reason


def fail(title, package_id, shared_state, reason="Unknown error"):
    """Mark download as failed.

    A failed download is an outcome, not a bug: offline releases, IP bans and
    missing links are warnings. A broken site is logged as an error where its
    issue is marked, an unexpected exception where it is caught.
    """
    try:
        warn(
            translate(
                "Reason for failure: {reason}", reason=_failure_description(reason)
            )
        )
        if connection_lost():
            # JDownloader dropped out during a native grab, which answers
            # that instead: the release itself did not fail
            return {"success": True, "title": title, "failed": True}
        StatsHelper(shared_state).increment_failed_downloads()
        blob = json.dumps({"title": title, "error": reason})
        shared_state.get_db("failed").store(package_id, json.dumps(blob))
        warn(translate('Package "{title}" marked as failed!', title=title))
    except Exception as e:
        error(
            translate(
                'Error marking package "{package_id}" as failed: {e}',
                package_id=package_id,
                e=e,
            )
        )
    return {"success": True, "title": title, "failed": True}
