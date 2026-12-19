# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import time
import traceback
from collections import defaultdict
from urllib.parse import urlparse

from quasarr.constants import (
    ARCHIVE_EXTENSIONS,
    EXTRACTION_COMPLETE_MARKERS,
    NOT_DOWNLOADABLE_MARKERS,
    PACKAGE_ID_PATTERN,
)
from quasarr.i18n import translate
from quasarr.providers.jd_cache import JDPackageCache
from quasarr.providers.log import debug, info, trace, trace_enabled
from quasarr.providers.statistics import StatsHelper
from quasarr.storage.categories import get_download_category_from_package_id

# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def is_extraction_complete(status):
    """Check if a JDownloader status string indicates extraction is complete (case-insensitive)."""
    if not status:
        return False
    status_lower = status.lower()
    return any(marker in status_lower for marker in EXTRACTION_COMPLETE_MARKERS)


def is_not_downloadable(status):
    """Check if a JDownloader status string marks a link as not downloadable (case-insensitive)."""
    if not status:
        return False
    status_lower = status.lower()
    return any(marker in status_lower for marker in NOT_DOWNLOADABLE_MARKERS)


def is_archive_file(filename, extraction_status=""):
    """Check if a file is an archive based on extension or extraction status."""
    if extraction_status:
        return True
    if not filename:
        return False
    filename_lower = filename.lower()
    return any(filename_lower.endswith(ext) for ext in ARCHIVE_EXTENSIONS)


def is_quasarr_package(package_id):
    """Check if a package ID belongs to Quasarr using strict pattern matching."""
    if not package_id:
        return False
    return bool(PACKAGE_ID_PATTERN.match(str(package_id)))


def _group_links(links):
    """Keep each device list separate and preserve its comment and mirror order."""
    grouped = defaultdict(list)
    for link in links or ():
        grouped[link.get("packageUUID")].append(link)
    return grouped


def get_links_comment(package, package_links):
    """Get the first non-empty comment from links matching the package UUID."""
    package_uuid = package.get("uuid")
    fallback_comment = None
    if package_uuid and package_links:
        for link in package_links:
            if link.get("packageUUID") != package_uuid:
                continue
            comment = link.get("comment")
            if not comment:
                continue
            if is_quasarr_package(comment):
                trace(
                    translate(
                        "Found comment '{comment}' for package {package_uuid}",
                        comment=comment,
                        package_uuid=package_uuid,
                    )
                )
                return comment
            if fallback_comment is None:
                fallback_comment = comment
    if fallback_comment:
        trace(
            translate(
                "Using non-Quasarr fallback comment '{fallback_comment}' for package {package_uuid}",
                fallback_comment=fallback_comment,
                package_uuid=package_uuid,
            )
        )
        return fallback_comment
    return None


def get_links_status(package, all_links, is_archive=False):
    """
    Determine the status of links in a package.

    Returns dict with:
        - all_finished: bool - True if all links are done (download + extraction if applicable)
        - eta: int or None - estimated time remaining
        - error: str or None - error message if any
        - offline_mirror_linkids: list - offline link UUIDs to clean up (online mirror exists)
        - not_downloadable_linkids: list - "not downloadable" link UUIDs to remove by id (online mirror exists)
        - file_error_linkids: list - file-error (statusIconKey "false") link UUIDs to remove by id (online mirror exists)
    """
    package_uuid = package.get("uuid")
    package_name = package.get("name", "unknown")
    trace(
        translate(
            "Checking package '{package_name}' ({package_uuid}), is_archive={is_archive}",
            package_name=package_name,
            package_uuid=package_uuid,
            is_archive=is_archive,
        )
    )

    links_in_package = []
    if package_uuid and all_links:
        for link in all_links:
            if link.get("packageUUID") == package_uuid:
                links_in_package.append(link)

    trace(translate("Found {count} links in package", count=len(links_in_package)))

    all_finished = True
    eta = None
    error = None

    # SAFETY: Track if ANY link has extraction activity - this overrides is_archive=False
    # Catches cases where archive detection failed but extraction is clearly happening
    has_extraction_activity = False

    # Group links by mirror domain
    mirrors = defaultdict(list)
    for link in links_in_package:
        url = link.get("url", "")
        base_domain = urlparse(url).netloc
        mirrors[base_domain].append(link)

    # Classify the three ways a single link can be unusable while a sibling
    # mirror is fine. They surface through different JD signals depending on the
    # list a link sits in:
    #   - offline       : availability == "offline" (linkgrabber only)
    #   - not-downloadable: status contains "Not downloadable!" (availability stays "online")
    #   - file error    : statusIconKey == "false" (how the download list reports dead links)
    def _is_offline(link):
        return link.get("availability", "").lower() == "offline"

    def _is_file_error(link):
        return str(link.get("statusIconKey", "")).lower() == "false"

    def _is_not_downloadable(link):
        return is_not_downloadable(link.get("status"))

    # A link counts toward a "healthy mirror" only if it is none of the above.
    # JD only reports "availability" in the linkgrabber; download-list links
    # have it empty, so an empty value is treated as online.
    def _link_is_online(link):
        if _is_offline(link) or _is_not_downloadable(link) or _is_file_error(link):
            return False
        return link.get("availability", "").lower() in ("online", "")

    has_mirror_all_online = False
    for domain, mirror_links in mirrors.items():
        if all(_link_is_online(link) for link in mirror_links):
            has_mirror_all_online = True
            debug(
                translate(
                    "Mirror '{domain}' has all {count} links online",
                    domain=domain,
                    count=len(mirror_links),
                )
            )
            break

    # Collect link IDs to clean up, but only when a healthy mirror can still
    # finish the package, otherwise the error path marks the release failed.
    # Offline links are removed via JD's DELETE_OFFLINE filter (linkgrabber);
    # not-downloadable and file-error links keep availability "online" / are in
    # the download list, so DELETE_OFFLINE skips them and they are removed by id.
    # The lists are mutually exclusive so an id is never removed twice.
    offline_links = [link for link in links_in_package if _is_offline(link)]
    not_downloadable_links = [
        link
        for link in links_in_package
        if _is_not_downloadable(link) and not _is_offline(link)
    ]
    file_error_links = [
        link
        for link in links_in_package
        if _is_file_error(link)
        and not _is_offline(link)
        and not _is_not_downloadable(link)
    ]

    def _ids(links):
        return [link.get("uuid") for link in links] if has_mirror_all_online else []

    offline_mirror_linkids = _ids(offline_links)
    not_downloadable_linkids = _ids(not_downloadable_links)
    file_error_linkids = _ids(file_error_links)

    if offline_links or not_downloadable_links or file_error_links:
        debug(
            translate(
                "{offline} offline, {unavailable} not-downloadable, {file_errors} file-error links, has_mirror_all_online={has_mirror_all_online}",
                offline=len(offline_links),
                unavailable=len(not_downloadable_links),
                file_errors=len(file_error_links),
                has_mirror_all_online=has_mirror_all_online,
            )
        )

    # First pass: detect if ANY link has extraction activity (for safety override)
    for link in links_in_package:
        if link.get("extractionStatus", ""):
            has_extraction_activity = True
            break

    if has_extraction_activity:
        debug(translate("Package has extraction activity detected"))

    # Second pass: check each link's status
    for link in links_in_package:
        link_name = link.get("name", "unknown")
        link_finished = link.get("finished", False)
        link_availability = link.get("availability", "").lower()
        link_extraction_status = link.get("extractionStatus", "").lower()
        link_status = link.get("status", "")
        link_status_icon = link.get("statusIconKey", "").lower()
        link_eta = link.get("eta", 0) // 1000 if link.get("eta") else 0

        if is_not_downloadable(link_status):
            link_availability = "not downloadable"

        # Determine if THIS LINK is an archive file
        link_is_archive_file = is_archive_file(link_name, link_extraction_status)

        link_status_preview = (
            link_status[:50] + "..." if len(link_status) > 50 else link_status
        )

        trace(
            translate(
                "Link '{link_name}': finished={link_finished}, is_archive_file={link_is_archive_file}, availability={link_availability}, extractionStatus='{link_extraction_status}', status='{link_status_preview}'",
                link_name=link_name,
                link_finished=link_finished,
                link_is_archive_file=link_is_archive_file,
                link_availability=link_availability,
                link_extraction_status=link_extraction_status,
                link_status_preview=link_status_preview,
            )
        )

        # Check for offline links
        if (
            link_availability in ["offline", "not downloadable"]
            and not has_mirror_all_online
        ):
            error = f"Links {link_availability} for all mirrors"
            debug(
                translate(
                    "ERROR - Link {link_availability} with no online mirror: {link_name}",
                    link_availability=link_availability,
                    link_name=link_name,
                )
            )

        # Check for file errors. With a healthy mirror present the bad link is
        # removed below instead of failing the whole package.
        if link_status_icon == "false" and not has_mirror_all_online:
            error = "File error in package"
            debug(
                translate(
                    "ERROR - File error in link: {link_name}", link_name=link_name
                )
            )

        # === MAIN LINK STATUS LOGIC ===

        if not link_finished:
            # Download not complete
            all_finished = False
            trace(
                translate(
                    "Link not finished (download in progress): {link_name}",
                    link_name=link_name,
                )
            )

        elif link_extraction_status and link_extraction_status != "successful":
            # Extraction is running or errored (applies to archive files only)
            if link_extraction_status == "error":
                error = link.get("status", "Extraction error")
                trace(
                    translate(
                        "Extraction ERROR on {link_name}: {error}",
                        link_name=link_name,
                        error=error,
                    )
                )
            elif link_extraction_status == "running":
                trace(
                    translate(
                        "Extraction RUNNING on {link_name}, eta={link_eta}s",
                        link_name=link_name,
                        link_eta=link_eta,
                    )
                )
                if link_eta > 0:
                    if eta is None or link_eta > eta:
                        eta = link_eta
            else:
                trace(
                    translate(
                        "Extraction status '{link_extraction_status}' on {link_name}",
                        link_extraction_status=link_extraction_status,
                        link_name=link_name,
                    )
                )
            all_finished = False

        elif link_is_archive_file:
            # This specific link IS an archive file - must have "extraction ok"
            if is_extraction_complete(link_status):
                trace(
                    translate("Archive link COMPLETE: {link_name}", link_name=link_name)
                )
            else:
                trace(
                    translate(
                        "Archive link WAITING for extraction: {link_name}, status='{link_status}'",
                        link_name=link_name,
                        link_status=link_status,
                    )
                )
                all_finished = False

        elif is_archive or has_extraction_activity:
            # Package is marked as archive but THIS link doesn't look like an archive file
            # (e.g., .mkv in a package with .rar files)
            # These non-archive files are finished when download is complete
            debug(
                translate(
                    "Non-archive link in archive package COMPLETE: {link_name}",
                    link_name=link_name,
                )
            )

        else:
            # Non-archive file in non-archive package - finished when downloaded
            debug(
                translate("Non-archive link COMPLETE: {link_name}", link_name=link_name)
            )

    trace(
        translate(
            "RESULT for '{package_name}': all_finished={all_finished}, eta={eta}, error={error}, is_archive={is_archive}, has_extraction_activity={has_extraction_activity}",
            package_name=package_name,
            all_finished=all_finished,
            eta=eta,
            error=error,
            is_archive=is_archive,
            has_extraction_activity=has_extraction_activity,
        )
    )

    return {
        "all_finished": all_finished,
        "eta": eta,
        "error": error,
        "offline_mirror_linkids": offline_mirror_linkids,
        "not_downloadable_linkids": not_downloadable_linkids,
        "file_error_linkids": file_error_linkids,
    }


def get_links_matching_package_uuid(package, package_links):
    """Get all link UUIDs belonging to a package."""
    package_uuid = package.get("uuid")
    link_ids = []

    if not isinstance(package_links, list):
        debug(
            translate(
                "get_links_matching_package_uuid: ERROR - expected list, got {type_name}",
                type_name=type(package_links).__name__,
            )
        )
        return link_ids

    if package_uuid:
        for link in package_links:
            if link.get("packageUUID") == package_uuid:
                link_ids.append(link.get("uuid"))
        debug(
            translate(
                "get_links_matching_package_uuid: Found {count} links for package {package_uuid}",
                count=len(link_ids),
                package_uuid=package_uuid,
            )
        )
    else:
        info(translate("Error - package uuid missing in delete request!"))
    return link_ids


def format_eta(seconds):
    """Format seconds as HH:MM:SS."""
    if seconds is None or seconds < 0:
        return "23:59:59"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hours:02}:{minutes:02}:{secs:02}"


def _record_failed_package(shared_state, error, effective_id):
    # Any JDownloader error state is a failed download, counted once per
    # package. Packages in the failed DB were already counted by fail().
    if error and effective_id:
        StatsHelper(shared_state).record_failed_package(effective_id)


# =============================================================================
# MAIN FUNCTIONS
# =============================================================================


def _auto_start_packages(
    device, linkgrabber_packages, grabber_groups, linkgrabber_collecting
):
    """Start the first Quasarr package waiting in the linkgrabber."""
    if not linkgrabber_collecting:
        debug(
            translate("Linkgrabber not collecting, checking for packages to auto-start")
        )

        packages_to_start = []
        links_to_start = []

        for package in linkgrabber_packages:
            package_links = grabber_groups.get(package.get("uuid"), ())
            comment = get_links_comment(package, package_links)
            if is_quasarr_package(comment):
                package_uuid = package.get("uuid")
                if package_uuid:
                    package_link_ids = [
                        link.get("uuid") for link in package_links if link.get("uuid")
                    ]
                    if package_link_ids:
                        debug(
                            translate(
                                "Found Quasarr package to start: {name} with {count} links",
                                name=package.get("name"),
                                count=len(package_link_ids),
                            )
                        )
                        packages_to_start.append(package_uuid)
                        links_to_start.extend(package_link_ids)
                    else:
                        info(
                            translate(
                                "Package {package_uuid} has no links in linkgrabber - skipping start",
                                package_uuid=package_uuid,
                            )
                        )
                    # Only start one package at a time
                    break

        if packages_to_start and links_to_start:
            debug(
                translate(
                    "Moving <g>{count}</g> packages with <g>{count_2}</g> links to download list",
                    count=len(packages_to_start),
                    count_2=len(links_to_start),
                )
            )
            try:
                device().linkgrabber.move_to_downloadlist(
                    links_to_start, packages_to_start
                )
                debug(
                    translate(
                        "Started {count} package downloads from linkgrabber",
                        count=len(packages_to_start),
                    )
                    if len(packages_to_start) > 1
                    else translate(
                        "Started {count} package download from linkgrabber",
                        count=len(packages_to_start),
                    )
                )
            except Exception as e:
                debug(translate("Failed to move packages to download list: {e}", e=e))
    else:
        debug(translate("Linkgrabber is collecting, skipping auto-start"))


def collect_packages(shared_state, _cache=None, auto_start=True, last_known=False):
    """
    Collect Quasarr package records from the protected DB, failed DB,
    linkgrabber, and downloader.

    This is the single package snapshot that the SABnzbd-compatible queue and
    history and the native API serialize. It also performs the side effects of
    a queue refresh: cleanup of unusable mirror links and auto-start.

    Args:
        shared_state: The shared state object
        _cache: INTERNAL USE ONLY. Used by delete_package() to share cached data
        auto_start: Whether to auto-start Quasarr packages from linkgrabber
                within a single request. External callers should never pass this.
        last_known: Answer from the last known JDownloader state instead of
                waiting for or failing on JDownloader (native API only).

    Returns:
        dict with "packages" (internal records), the JDownloader "cache" used,
        and "linkgrabber" state.
    """
    trace(translate("Starting package retrieval"))
    packages = []

    # Create cache for this request - only valid for duration of this call
    if _cache is None:
        if last_known:
            # Native API: never wait for JDownloader; answer from the last
            # known state while it is unreachable.
            cache = JDPackageCache(
                shared_state.values.get("device") or None, last_known=True
            )
        else:
            cache = JDPackageCache(shared_state.get_device())
        trace(translate("Created new JDPackageCache"))
    else:
        cache = _cache
        trace(translate("Using provided cache instance"))

    # The native API must never wait for JDownloader, also not for cleanup.
    if last_known:

        def device():
            return cache.device

    else:
        device = shared_state.get_device

    # === PROTECTED PACKAGES (CAPTCHA required) ===
    protected_packages = shared_state.get_db("protected").retrieve_all_titles()
    debug(
        translate(
            "Found <g>{count}</g> protected packages",
            count=len(protected_packages) if protected_packages else 0,
        )
    )

    if protected_packages:
        for package in protected_packages:
            package_id = package[0]
            try:
                data = json.loads(package[1])
                details = {
                    "title": data["title"],
                    "urls": data["links"],
                    "size_mb": data.get("size_mb"),
                    "password": data.get("password"),
                }
                packages.append(
                    {
                        "details": details,
                        "location": "queue",
                        "type": "protected",
                        "package_id": package_id,
                        "data": data,
                    }
                )
                trace(
                    translate(
                        "Protected package: '{title}' ({package_id})",
                        title=data["title"],
                        package_id=package_id,
                    )
                )
            except (json.JSONDecodeError, KeyError) as e:
                debug(
                    translate(
                        "Failed to parse protected package {package_id}: {e}",
                        package_id=package_id,
                        e=e,
                    )
                )

    # === FAILED PACKAGES ===
    failed_packages = shared_state.get_db("failed").retrieve_all_titles()
    debug(
        translate(
            "Found <g>{count}</g> failed packages",
            count=len(failed_packages) if failed_packages else 0,
        )
    )

    if failed_packages:
        for package in failed_packages:
            package_id = package[0]
            try:
                data = json.loads(package[1])
                # Handle double-encoded JSON
                if isinstance(data, str):
                    data = json.loads(data)

                details = {
                    "name": data.get("title", "Unknown"),
                    "bytesLoaded": 0,
                    "saveTo": "/",
                }
                error = data.get("error", "Unknown error")

                packages.append(
                    {
                        "details": details,
                        "location": "history",
                        "type": "failed",
                        "error": error,
                        "comment": package_id,
                        "uuid": package_id,
                    }
                )
                trace(
                    translate(
                        "Failed package: '{name}' ({package_id}): {error}",
                        name=details["name"],
                        package_id=package_id,
                        error=error,
                    )
                )
            except (json.JSONDecodeError, KeyError, TypeError) as e:
                debug(
                    translate(
                        "Failed to parse failed package {package_id}: {e}",
                        package_id=package_id,
                        e=e,
                    )
                )

    # === LINKGRABBER PACKAGES ===
    linkgrabber_packages = cache.linkgrabber_packages
    linkgrabber_links = cache.linkgrabber_links

    debug(
        translate(
            "Processing <g>{count}</g> linkgrabber packages",
            count=len(linkgrabber_packages),
        )
    )

    grabber_groups = _group_links(linkgrabber_links) if linkgrabber_packages else {}
    if linkgrabber_packages:
        for package in linkgrabber_packages:
            package_name = package.get("name", "unknown")
            package_uuid = package.get("uuid")

            package_links = grabber_groups.get(package_uuid, ())
            comment = package.get("comment")
            if not is_quasarr_package(comment):
                comment = get_links_comment(package, package_links)
            # Validate comment is a real ID - if not, ignore it
            if not is_quasarr_package(comment):
                comment = None

            link_details = get_links_status(package, package_links, is_archive=False)

            error = link_details["error"]
            offline_mirror_linkids = link_details["offline_mirror_linkids"]

            # Clean up offline links if we have online mirrors
            if offline_mirror_linkids and not cache.stale:
                debug(
                    translate(
                        "Cleaning up {count} offline links from '{package_name}'",
                        count=len(offline_mirror_linkids),
                        package_name=package_name,
                    )
                )
                try:
                    device().linkgrabber.cleanup(
                        "DELETE_OFFLINE",
                        "REMOVE_LINKS_ONLY",
                        "SELECTED",
                        offline_mirror_linkids,
                        [package_uuid],
                    )
                except Exception as e:
                    debug(translate("Failed to cleanup offline links: {e}", e=e))

            # Not-downloadable and file-error links keep availability "online"
            # (or have none), so DELETE_OFFLINE skips them; remove them by id so
            # they cannot stall the package while a healthy mirror exists.
            remove_by_id = (
                link_details["not_downloadable_linkids"]
                + link_details["file_error_linkids"]
            )
            if remove_by_id and not cache.stale:
                debug(
                    translate(
                        "Removing {count} unusable links from '{package_name}'",
                        count=len(remove_by_id),
                        package_name=package_name,
                    )
                )
                try:
                    # package_ids must be empty: passing the package id would
                    # remove the whole package, not just the unusable links.
                    device().linkgrabber.remove_links(
                        remove_by_id,
                        [],
                    )
                except Exception as e:
                    debug(translate("Failed to remove unusable links: {e}", e=e))

            location = "history" if error else "queue"
            _record_failed_package(shared_state, error, comment or package_uuid)
            packages.append(
                {
                    "details": package,
                    "location": location,
                    "type": "linkgrabber",
                    "comment": comment,
                    "uuid": package_uuid,
                    "error": error,
                }
            )
            trace(
                translate(
                    "Linkgrabber package: '{package_name}' -> {location}",
                    package_name=package_name,
                    location=location,
                )
            )

    # === DOWNLOADER PACKAGES ===
    downloader_packages = cache.downloader_packages
    downloader_links = cache.downloader_links

    debug(
        translate(
            "Processing <g>{count}</g> downloader packages with <g>{count_2}</g> links",
            count=len(downloader_packages),
            count_2=len(downloader_links),
        )
    )

    if downloader_packages and downloader_links:
        download_groups = _group_links(downloader_links)
        # ONE bulk API call for all archive detection, with safety fallbacks
        archive_package_uuids = cache.detect_all_archives(
            downloader_packages, downloader_links, grouped_links=download_groups
        )
        debug(
            translate(
                "Archive detection complete - {count} packages are archives",
                count=len(archive_package_uuids),
            )
        )

        for package in downloader_packages:
            package_name = package.get("name", "unknown")
            package_uuid = package.get("uuid")

            package_links = download_groups.get(package_uuid, ())
            comment = package.get("comment")
            if not is_quasarr_package(comment):
                comment = get_links_comment(package, package_links)
            # Validate comment is a real ID - if not, ignore it
            if not is_quasarr_package(comment):
                comment = None

            # Lookup from cache (populated by detect_all_archives above)
            is_archive = (
                package_uuid in archive_package_uuids if package_uuid else False
            )
            debug(
                translate(
                    "Package '{package_name}' is_archive={is_archive}",
                    package_name=package_name,
                    is_archive=is_archive,
                )
            )

            link_details = get_links_status(package, package_links, is_archive)

            error = link_details["error"]
            finished = link_details["all_finished"]

            # Links can go offline, flip to "Not downloadable!", or hit a file
            # error after auto-start, while they sit in the downloader list. The
            # linkgrabber's DELETE_OFFLINE cleanup never runs here, so remove all
            # three kinds by id (when a healthy mirror exists), otherwise the
            # dead link holds the package at all_finished=false forever.
            removable_linkids = (
                link_details["offline_mirror_linkids"]
                + link_details["not_downloadable_linkids"]
                + link_details["file_error_linkids"]
            )
            if removable_linkids and not cache.stale:
                debug(
                    translate(
                        "Removing {count} unusable links from downloader package '{package_name}'",
                        count=len(removable_linkids),
                        package_name=package_name,
                    )
                )
                try:
                    # package_ids must be empty: passing the package id would
                    # remove the whole package, not just the unusable links.
                    device().downloads.remove_links(
                        removable_linkids,
                        [],
                    )
                except Exception as e:
                    debug(translate("Failed to remove unusable links: {e}", e=e))

            # Additional check: if download is 100% complete and no ETA, it's finished
            # This catches non-archive packages or when archive detection fails
            if not finished and not error:
                bytes_total = int(package.get("bytesTotal", 0))
                bytes_loaded = int(package.get("bytesLoaded", 0))
                pkg_eta = package.get("eta")

                # If download is complete and no ETA (paused/finished state)
                if bytes_total > 0 and bytes_loaded >= bytes_total and pkg_eta is None:
                    # Only mark as finished if it's not an archive
                    if not is_archive:
                        trace(
                            translate(
                                "Package '{package_name}' bytes complete and not archive -> marking finished",
                                package_name=package_name,
                            )
                        )
                        finished = True
                    else:
                        trace(
                            translate(
                                "Package '{package_name}' bytes complete BUT is_archive=True -> NOT marking finished yet",
                                package_name=package_name,
                            )
                        )

            if not finished and link_details["eta"]:
                package["eta"] = link_details["eta"]

            location = "history" if error or finished else "queue"
            _record_failed_package(shared_state, error, comment or package_uuid)

            trace(
                translate(
                    "Package '{package_name}' -> location={location}, finished={finished}, error={error}, is_archive={is_archive}",
                    package_name=package_name,
                    location=location,
                    finished=finished,
                    error=error,
                    is_archive=is_archive,
                )
            )

            packages.append(
                {
                    "details": package,
                    "location": location,
                    "type": "downloader",
                    "comment": comment,
                    "uuid": package_uuid,
                    "error": error,
                    "is_archive": is_archive,
                    "extraction_ok": finished and is_archive,
                }
            )

    linkgrabber_collecting = bool(cache.is_collecting)

    if auto_start and not cache.stale:
        _auto_start_packages(
            device, linkgrabber_packages, grabber_groups, linkgrabber_collecting
        )
    if last_known:
        cache.remember()

    return {
        "packages": packages,
        "cache": cache,
        # True when JDownloader could not be read and its part of the
        # packages is the last known state.
        "stale": cache.stale,
        "auto_start": lambda: _auto_start_packages(
            device, linkgrabber_packages, grabber_groups, linkgrabber_collecting
        ),
        "linkgrabber": {
            "is_collecting": linkgrabber_collecting,
            "is_stopped": not linkgrabber_collecting,
        },
    }


def get_packages(shared_state, _cache=None, auto_start=True):
    """
    Get all packages from protected DB, failed DB, linkgrabber, and downloader.

    Args:
        shared_state: The shared state object
        _cache: INTERNAL USE ONLY. Used by delete_package() to share cached data
        auto_start: Whether to auto-start Quasarr packages from linkgrabber
                within a single request. External callers should never pass this.
    """
    # Auto-start runs after the queue and history are built, as it always has.
    snapshot = collect_packages(shared_state, _cache=_cache, auto_start=False)
    packages = snapshot["packages"]
    downloads = {
        "queue": [],
        "history": [],
        "linkgrabber": dict(snapshot["linkgrabber"]),
    }

    queue_index = 0
    history_index = 0

    for package in packages:
        package_id = None

        if package["location"] == "queue":
            time_left = "23:59:59"
            storage = ""

            if package["type"] == "linkgrabber":
                details = package["details"]
                name = f"[Linkgrabber] {details.get('name', 'unknown')}"
                storage = details.get("saveTo", "")
                try:
                    bytes_total = int(details.get("bytesTotal", 0))
                    mb = mb_left = bytes_total / (1024 * 1024)
                except (KeyError, TypeError, ValueError):
                    bytes_total = 0
                    mb = mb_left = 0
                package_id = package["comment"]
                category = get_download_category_from_package_id(package_id)
                package_type = "linkgrabber"
                package_uuid = package["uuid"]

            elif package["type"] == "downloader":
                details = package["details"]
                status = "Downloading"
                storage = details.get("saveTo", "")
                pkg_eta = details.get("eta")
                bytes_total = int(details.get("bytesTotal", 0))
                bytes_loaded = int(details.get("bytesLoaded", 0))

                mb = bytes_total / (1024 * 1024)
                mb_left = (
                    (bytes_total - bytes_loaded) / (1024 * 1024) if bytes_total else 0
                )
                if mb_left < 0:
                    mb_left = 0

                if pkg_eta is None:
                    status = "Paused"
                else:
                    time_left = format_eta(int(pkg_eta))
                    if mb_left == 0:
                        status = "Extracting"

                name = f"[{status}] {details.get('name', 'unknown')}"
                package_id = package["comment"]
                category = get_download_category_from_package_id(package_id)
                package_type = "downloader"
                package_uuid = package["uuid"]

            else:  # protected
                details = package["details"]
                name = f"[CAPTCHA not solved!] {details.get('title', 'unknown')}"
                mb = mb_left = details.get("size_mb") or 0
                bytes_total = 0  # Protected packages don't have reliable byte data
                package_id = package.get("package_id")
                category = get_download_category_from_package_id(package_id)
                package_type = "protected"
                package_uuid = None

            # Use package_id if available, otherwise use uuid as fallback for non-Quasarr packages
            effective_id = package_id or package_uuid

            if effective_id:
                try:
                    percentage = int(100 * (mb - mb_left) / mb) if mb > 0 else 0
                except (ZeroDivisionError, ValueError, TypeError):
                    percentage = 0

                downloads["queue"].append(
                    {
                        "index": queue_index,
                        "nzo_id": effective_id,
                        "priority": "Normal",
                        "filename": name,
                        "cat": category,
                        "mbleft": int(float(mb_left)) if mb_left else 0,
                        "mb": int(float(mb)) if mb else 0,
                        "bytes": bytes_total,
                        "status": "Downloading",
                        "percentage": percentage,
                        "timeleft": time_left,
                        "type": package_type,
                        "uuid": package_uuid,
                        "is_archive": package.get("is_archive", False),
                        "storage": storage,
                    }
                )
                queue_index += 1
            else:
                debug(
                    translate(
                        "Skipping queue package without package_id or uuid: {name}",
                        name=name,
                    )
                )

        elif package["location"] == "history":
            details = package["details"]
            name = details.get("name", "unknown")
            try:
                # Use bytesLoaded first, fall back to bytesTotal for failed/incomplete downloads
                size = int(details.get("bytesLoaded", 0)) or int(
                    details.get("bytesTotal", 0)
                )
            except (KeyError, TypeError, ValueError):
                size = 0
            storage = details.get("saveTo", "/")

            package_id = package.get("comment")
            # Use package_id if available, otherwise use uuid as fallback for non-Quasarr packages
            effective_id = package_id or package.get("uuid")
            category = get_download_category_from_package_id(package_id)

            error = package.get("error")
            fail_message = ""
            if error:
                status = "Failed"
                fail_message = str(error)
            else:
                status = "Completed"

            downloads["history"].append(
                {
                    "fail_message": fail_message,
                    "category": category,
                    "storage": storage,
                    "status": status,
                    "nzo_id": effective_id,
                    "name": name,
                    "bytes": int(size),
                    "percentage": 100,
                    "type": package.get(
                        "type", "downloader"
                    ),  # FIX: Use original type, default to downloader
                    "uuid": package.get("uuid"),
                    "is_archive": package.get("is_archive", False),
                    "extraction_ok": package.get("extraction_ok", False),
                    "extraction_status": "SUCCESSFUL"
                    if package.get("extraction_ok", False)
                    else "RUNNING"
                    if package.get("is_archive", False)
                    else "",
                }
            )
            history_index += 1
        else:
            info(
                translate(
                    "Invalid package location {location}", location=package["location"]
                )
            )

    if auto_start:
        snapshot["auto_start"]()

    trace(
        translate(
            "COMPLETE - queue={count}, history={count_2}",
            count=len(downloads["queue"]),
            count_2=len(downloads["history"]),
        )
    )

    # Summary overview for quick debugging
    if (downloads["queue"] or downloads["history"]) and trace_enabled():
        trace("=" * 60)
        trace(translate("PACKAGE SUMMARY"))
        trace("=" * 60)
        trace(translate("  CACHE: {stats}", stats=snapshot["cache"].get_stats()))
        trace("-" * 60)
        for item in downloads["queue"]:
            is_archive = item.get("is_archive", False)
            archive_indicator = translate("[ARCHIVE]") if is_archive else ""
            mb = item.get("mb", 0)
            size_str = f"{mb:.0f} MB" if mb < 1024 else f"{mb / 1024:.1f} GB"
            trace(
                translate(
                    "  QUEUE: {filename}{ellipsis}",
                    filename=item["filename"][:50],
                    ellipsis="..." if len(item["filename"]) > 50 else "",
                )
            )
            trace(
                f"         -> {item['percentage']}% | {item['timeleft']} | {size_str} | {item['cat']} {archive_indicator}"
            )
        for item in downloads["history"]:
            status_icon = "✅" if item["status"] == "Completed" else "✗"
            is_archive = item.get("is_archive")
            extraction_ok = item.get("extraction_ok", False)
            # Only show archive status if we know it's an archive
            if is_archive:
                archive_status = translate(
                    "[ARCHIVE: {status}]",
                    status=translate("EXTRACTED ✅")
                    if extraction_ok
                    else translate("NOT EXTRACTED"),
                )
            else:
                archive_status = ""
            # Format size
            size_bytes = item.get("bytes", 0)
            if size_bytes > 0:
                size_mb = size_bytes / (1024 * 1024)
                size_str = (
                    f"{size_mb:.0f} MB"
                    if size_mb < 1024
                    else f"{size_mb / 1024:.1f} GB"
                )
            else:
                size_str = "? MB"
            trace(
                translate(
                    "  HISTORY: {name}{ellipsis}",
                    name=item["name"][:50],
                    ellipsis="..." if len(item["name"]) > 50 else "",
                )
            )
            trace(
                f"           -> {status_icon} {item['status']} | {size_str} | {item['category']} {archive_status}"
            )
            if item.get("fail_message"):
                trace(
                    translate(
                        "              Error: {fail_message}",
                        fail_message=item["fail_message"],
                    )
                )
        trace("=" * 60)

    return downloads


def delete_package(
    shared_state,
    package_id,
    package_title=None,
    missing_ok=False,
    delete_files=True,
    device=None,
):
    """Delete a package from JDownloader and/or the database.

    With a device handle, a lost connection fails the delete instead of
    waiting in the reconnect loop of shared_state.get_device().
    """
    get_device = (lambda: device) if device is not None else shared_state.get_device
    debug(
        translate(
            "delete_package: Starting deletion of package {package_id} (title: {package_title})",
            package_id=package_id,
            package_title=package_title,
        )
    )

    try:
        # Create cache for this single delete operation
        # Safe to reuse within this request since we fetch->find->delete atomically
        # With a device handle, a failed read must not look like an empty queue
        cache = JDPackageCache(get_device(), last_known=device is not None)

        packages = get_packages(shared_state, _cache=cache, auto_start=False)
        if device is not None and cache.stale:
            info(
                translate(
                    "Could not read JDownloader to delete package {package_id}",
                    package_id=package_id,
                )
            )
            return False
        package_lists = {
            "queue": packages.get("queue", []),
            "history": packages.get("history", []),
        }

        matches = []

        # 1. Try to find by ID
        for _package_location, package_collection in package_lists.items():
            for package in package_collection:
                if str(package.get("nzo_id", "")) == str(package_id):
                    matches.append(package)

        # 2. If not found by ID, try to find by Title
        if not matches and package_title:
            debug(
                translate(
                    "delete_package: ID '{package_id}' not found, trying title '{package_title}'",
                    package_id=package_id,
                    package_title=package_title,
                )
            )
            for package_location, package_collection in package_lists.items():
                for package in package_collection:
                    # Queue items use 'filename', History items use 'name'
                    name = (
                        package.get("filename")
                        if package_location == "queue"
                        else package.get("name")
                    )

                    # Clean up name for comparison if in queue (remove status prefixes)
                    if package_location == "queue" and name:
                        for prefix in [
                            "[Downloading] ",
                            "[Extracting] ",
                            "[Paused] ",
                            "[Linkgrabber] ",
                            "[CAPTCHA not solved!] ",
                        ]:
                            name = name.replace(prefix, "")

                    if name and package_title:
                        normalized_name = " ".join(str(name).split()).lower()
                        normalized_title = " ".join(str(package_title).split()).lower()
                        if (
                            normalized_name == normalized_title
                            or normalized_name in normalized_title
                            or normalized_title in normalized_name
                        ):
                            matches.append(package)

        if not matches:
            if missing_ok:
                info(
                    translate(
                        "Package {package_id} already absent; delete treated as complete",
                        package_id=package_id,
                    )
                )
                return True
            info(
                translate(
                    "Failed to delete package {package_id} - not found by ID or Title",
                    package_id=package_id,
                )
            )
            return False

        success = False
        for package in matches:
            package_type = package.get("type")
            package_uuid = package.get("uuid")

            # Get title for logging
            deleted_title = package.get("filename") or package.get("name") or "Unknown"

            debug(
                translate(
                    "delete_package: Found package to delete - type={package_type}, uuid={package_uuid}, package={package}",
                    package_type=package_type,
                    package_uuid=package_uuid,
                    package=package,
                )
            )

            # Perform deletion based on package type
            if package_type in ["linkgrabber", "downloader"]:
                if not package_uuid:
                    debug(
                        translate(
                            "delete_package: Cannot delete {package_type} package - UUID is missing",
                            package_type=package_type,
                        )
                    )
                    continue

                # Collect link IDs if available in cache
                lg_link_ids = []
                dl_link_ids = []

                if package_type == "linkgrabber":
                    lg_link_ids = get_links_matching_package_uuid(
                        package, cache.linkgrabber_links
                    )
                elif package_type == "downloader":
                    dl_link_ids = get_links_matching_package_uuid(
                        package, cache.downloader_links
                    )

                debug(
                    translate(
                        "delete_package: Deleting package {package_uuid} from BOTH Linkgrabber and Downloader",
                        package_uuid=package_uuid,
                    )
                )

                cleanup_mode = (
                    "REMOVE_LINKS_AND_DELETE_FILES"
                    if delete_files
                    else "REMOVE_LINKS_ONLY"
                )

                # 1. Delete from Linkgrabber
                try:
                    get_device().linkgrabber.cleanup(
                        "DELETE_ALL",
                        cleanup_mode,
                        "SELECTED",
                        lg_link_ids,
                        [package_uuid],
                    )
                except Exception as e:
                    debug(
                        translate(
                            "delete_package: Linkgrabber cleanup failed: {e}", e=e
                        )
                    )

                # 2. Delete from Downloader
                try:
                    get_device().downloads.cleanup(
                        "DELETE_ALL",
                        cleanup_mode,
                        "SELECTED",
                        dl_link_ids,
                        [package_uuid],
                    )
                except Exception as e:
                    debug(
                        translate("delete_package: Downloads cleanup failed: {e}", e=e)
                    )

                # 3. Verify deletion from BOTH with polling.
                # JDownloader cleanup is asynchronous and may need a few seconds.
                lg_gone = False
                dl_gone = False
                verification_deadline = time.time() + 15

                while time.time() < verification_deadline:
                    lg_gone = False
                    dl_gone = False

                    try:
                        current_lg_packages = get_device().linkgrabber.query_packages()
                        lg_gone = not any(
                            p.get("uuid") == package_uuid for p in current_lg_packages
                        )
                    except Exception:
                        lg_gone = False

                    try:
                        current_dl_packages = get_device().downloads.query_packages()
                        dl_gone = not any(
                            p.get("uuid") == package_uuid for p in current_dl_packages
                        )
                    except Exception:
                        dl_gone = False

                    if lg_gone and dl_gone:
                        break

                    time.sleep(0.5)

                if not lg_gone:
                    info(
                        translate(
                            "Verification failed: Package {deleted_title} still exists in linkgrabber",
                            deleted_title=deleted_title,
                        )
                    )
                if not dl_gone:
                    info(
                        translate(
                            "Verification failed: Package {deleted_title} still exists in downloader",
                            deleted_title=deleted_title,
                        )
                    )

                if lg_gone and dl_gone:
                    info(
                        translate(
                            "Deleted package <y>{deleted_title}</y> from JDownloader",
                            deleted_title=deleted_title,
                        )
                    )
                    success = True

            elif package_type in ["protected", "failed"]:
                db_id = package.get("nzo_id")
                if not db_id:
                    debug(
                        translate(
                            "delete_package: Cannot delete {package_type} package - ID is missing",
                            package_type=package_type,
                        )
                    )
                    continue

                debug(
                    translate(
                        "delete_package: Deleting {db_id} from BOTH Protected and Failed DBs",
                        db_id=db_id,
                    )
                )

                # 1. Delete from Protected
                try:
                    shared_state.get_db("protected").delete(db_id)
                except Exception as e:
                    debug(
                        translate(
                            "delete_package: Protected DB delete exception: {e}", e=e
                        )
                    )

                # 2. Delete from Failed
                try:
                    shared_state.get_db("failed").delete(db_id)
                except Exception as e:
                    debug(
                        translate(
                            "delete_package: Failed DB delete exception: {e}", e=e
                        )
                    )

                # 3. Verify deletion from BOTH
                protected_exists = shared_state.get_db("protected").retrieve(db_id)
                failed_exists = shared_state.get_db("failed").retrieve(db_id)

                if protected_exists:
                    info(
                        translate(
                            "Verification failed: Package {deleted_title} still exists in protected DB",
                            deleted_title=deleted_title,
                        )
                    )

                if failed_exists:
                    info(
                        translate(
                            "Verification failed: Package {deleted_title} still exists in failed DB",
                            deleted_title=deleted_title,
                        )
                    )

                if not protected_exists and not failed_exists:
                    info(
                        translate(
                            "Deleted package <y>{deleted_title}</y> from DBs",
                            deleted_title=deleted_title,
                        )
                    )
                    success = True

        return success

    except Exception as e:
        info(translate("Failed to delete package {package_id}", package_id=package_id))
        debug(
            translate(
                "delete_package: Exception during deletion: {type_name}: {e}",
                type_name=type(e).__name__,
                e=e,
            )
        )
        debug(
            translate(
                "delete_package: Traceback: {format_exc}",
                format_exc=traceback.format_exc(),
            )
        )
        return False
