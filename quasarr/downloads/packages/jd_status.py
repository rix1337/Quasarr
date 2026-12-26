# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from collections import defaultdict
from urllib.parse import urlparse

from quasarr.constants import (
    ARCHIVE_EXTENSIONS,
    EXTRACTION_COMPLETE_MARKERS,
    NOT_DOWNLOADABLE_MARKERS,
    PACKAGE_ID_PATTERN,
)
from quasarr.i18n import translate
from quasarr.providers.log import debug, info, trace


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


def get_links_status(package, all_links, is_archive=False, job_links=None):
    """
    Determine the status of links in a package.

    job_links are the links of all packages of the same download, for the
    decision whether a mirror can still finish it.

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
    for link in job_links or links_in_package:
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
