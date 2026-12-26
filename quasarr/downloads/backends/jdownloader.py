# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import time
from collections import defaultdict

from quasarr.downloads.backends import jd_submissions
from quasarr.downloads.backends.contract import Snapshot, Submission
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.downloads.packages import (
    _delete_local_records,
    _format_rows,
    _matching_rows,
)
from quasarr.downloads.packages.jd_status import (
    _group_links,
    get_links_comment,
    get_links_matching_package_uuid,
    get_links_status,
    is_quasarr_package,
)
from quasarr.i18n import LogMessage, translate
from quasarr.providers.jd_cache import JDPackageCache
from quasarr.providers.log import debug, info, trace, trace_enabled


def _package_id(package, package_links):
    """The Quasarr ID in the comment of a package or its links, if any."""
    comment = package.get("comment")
    if not is_quasarr_package(comment):
        comment = get_links_comment(package, package_links)
    return comment if is_quasarr_package(comment) else None


def _join_split_packages(records):
    """One record per Quasarr ID.

    JDownloader puts a link it recognizes late into a package of its own. The
    download is only complete once all of its packages are.
    """
    jobs = defaultdict(dict)
    for index, record in enumerate(records):
        # A package can be in both lists while it moves to the downloads. The
        # download list comes last and knows more.
        native_id = record["uuid"] or f"unknown-{index}"
        jobs[record["comment"] or f"unowned-{index}"][native_id] = record
    return [_join_records(list(parts.values())) for parts in jobs.values()]


def _join_records(parts):
    if len(parts) == 1:
        return parts[0]

    def size(record, key="bytesTotal"):
        return int(record["details"].get(key) or 0)

    failed = [record for record in parts if record["error"]]
    active = [record for record in parts if record["location"] == "queue"]
    main = max(
        failed or active or parts,
        key=lambda record: (record["type"] == "downloader", size(record)),
    )
    etas = [
        record["details"]["eta"]
        for record in active
        if record["details"].get("eta") is not None
    ]
    is_archive = any(record.get("is_archive") for record in parts)
    return {
        **main,
        "details": {
            **main["details"],
            "bytesTotal": sum(size(record) for record in parts),
            "bytesLoaded": sum(size(record, "bytesLoaded") for record in parts),
            "eta": max(etas, default=None),
        },
        "is_archive": is_archive,
        "extraction_ok": is_archive and not failed and not active,
    }


def _snapshot(device, cache, advance, join=True):
    packages = []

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

    downloader_packages = cache.downloader_packages
    downloader_links = cache.downloader_links
    download_groups = _group_links(downloader_links) if downloader_packages else {}

    # Mirrors are judged for the whole download, also when it is split
    job_links = defaultdict(list)
    for native_packages, groups in (
        (linkgrabber_packages, grabber_groups),
        (downloader_packages, download_groups),
    ):
        for package in native_packages:
            package_links = groups.get(package.get("uuid"), ())
            job_links[_package_id(package, package_links)].extend(package_links)
    job_links.pop(None, None)

    if linkgrabber_packages:
        for package in linkgrabber_packages:
            package_name = package.get("name", "unknown")
            package_uuid = package.get("uuid")

            package_links = grabber_groups.get(package_uuid, ())
            comment = _package_id(package, package_links)

            link_details = get_links_status(
                package,
                package_links,
                is_archive=False,
                job_links=job_links.get(comment),
            )

            error = link_details["error"]
            offline_mirror_linkids = link_details["offline_mirror_linkids"]

            # Clean up offline links if we have online mirrors
            if advance and not cache.stale and offline_mirror_linkids:
                debug(
                    translate(
                        "Cleaning up {count} offline links from '{package_name}'",
                        count=len(offline_mirror_linkids),
                        package_name=package_name,
                    )
                )
                try:
                    device.linkgrabber.cleanup(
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
            if advance and not cache.stale and remove_by_id:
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
                    device.linkgrabber.remove_links(
                        remove_by_id,
                        [],
                    )
                except Exception as e:
                    debug(translate("Failed to remove unusable links: {e}", e=e))

            location = "history" if error else "queue"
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
    debug(
        translate(
            "Processing <g>{count}</g> downloader packages with <g>{count_2}</g> links",
            count=len(downloader_packages),
            count_2=len(downloader_links),
        )
    )

    if downloader_packages and (downloader_links or not advance):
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
            comment = _package_id(package, package_links)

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

            link_details = get_links_status(
                package, package_links, is_archive, job_links=job_links.get(comment)
            )

            error = link_details["error"]
            finished = bool(downloader_links) and link_details["all_finished"]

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
            if advance and not cache.stale and removable_linkids:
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
                    device.downloads.remove_links(
                        removable_linkids,
                        [],
                    )
                except Exception as e:
                    debug(translate("Failed to remove unusable links: {e}", e=e))

            # Additional check: if download is 100% complete and no ETA, it's finished
            # This catches non-archive packages or when archive detection fails
            if downloader_links and not finished and not error:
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

    if join:
        packages = _join_split_packages(packages)
    downloads = _format_rows(packages)
    linkgrabber = None
    linkgrabber_collecting = False
    if advance:
        # Only starting packages needs this. A delete must not fail over it.
        linkgrabber_collecting = bool(cache.is_collecting)
        linkgrabber = {
            "is_collecting": linkgrabber_collecting,
            "is_stopped": not linkgrabber_collecting,
        }

    # === AUTO-START QUASARR PACKAGES ===
    if (
        advance
        and not cache.stale
        and not linkgrabber_collecting
        and cache.collection_check_failed is not True
    ):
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
                device.linkgrabber.move_to_downloadlist(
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
    elif advance:
        debug(translate("Linkgrabber is collecting, skipping auto-start"))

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
        trace(translate("  CACHE: {stats}", stats=cache.get_stats()))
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
    return Snapshot(
        downloads["queue"],
        downloads["history"],
        # The lists that could be read stay visible next to one that could not.
        available=not cache.stale and cache.read_failed is not True,
        linkgrabber=linkgrabber,
        records=packages,
    )


def _package_absent(query, package_uuid):
    """Only a successful and identifiable package list can confirm removal."""
    try:
        rows = query()
        return isinstance(rows, list) and all(
            isinstance(row, dict) and row.get("uuid") and row["uuid"] != package_uuid
            for row in rows
        )
    except Exception:
        return False


class JDownloaderBackend:
    def __init__(self, shared_state):
        self.shared_state = shared_state

    def _device(self):
        from quasarr.downloads.backends import mixed_mode

        if mixed_mode(self.shared_state):
            # JD reconnects on its own worker. Never stall the other downloaders on it.
            return self.shared_state.values.get("device")
        # The legacy API waits for JDownloader, so its jobs never look gone.
        return self.shared_state.get_device()

    def _selected(self):
        if not self.shared_state.values.get("configfile"):
            return True
        from quasarr.downloads.backends.config import selected_backend

        return selected_backend(self.shared_state) == "jdownloader"

    def submit(self, request):
        from quasarr.downloads.backends import existing_submission, forget_receipts

        package_id = request.package_id
        unavailable = object()

        def send(device):
            # Reconnecting can take minutes. Never add links to a downloader the
            # user has switched away from in the meantime. The lock is not held while
            # sending, so other grabs and a switch never wait for JDownloader.
            with selection_lock:
                if not self._selected():
                    return unavailable
                existing = existing_submission(self.shared_state, package_id)
                if existing is not None:
                    return existing
                nonce = jd_submissions.reserve(self.shared_state, package_id)
            accepted = False
            try:
                # Even without an answer JDownloader may have the links. An old
                # receipt would then send their removal to the wrong downloader.
                forget_receipts(self.shared_state, package_id)
                response = add_links(device)
                accepted = bool(response)
                return response
            finally:
                with selection_lock:
                    jd_submissions.settle(
                        self.shared_state, package_id, nonce, accepted
                    )

        def add_links(device):
            return device.linkgrabber.add_links(
                params=[
                    {
                        "autostart": False,
                        "links": json.dumps(list(request.urls)),
                        "packageName": request.title,
                        "extractPassword": request.archive_password,
                        "priority": "DEFAULT",
                        "downloadPassword": request.download_password,
                        "destinationFolder": "Quasarr/<jd:packagename>",
                        "comment": request.package_id,
                        "overwritePackagizerRules": True,
                    }
                ]
            )

        response = self.shared_state.run_device_request(
            "submit links to linkgrabber",
            send,
            default=unavailable,
            wanted=self._selected,
        )
        if isinstance(response, Submission):
            return response
        # The transport answers False when JDownloader can't be reached.
        if response is unavailable or response is False:
            return Submission("unavailable", LogMessage("JDownloader is unavailable."))
        if response:
            return Submission("accepted")
        return Submission(
            "rejected", LogMessage("JDownloader did not accept the links.")
        )

    def snapshot(self, advance=True, cache=None, last_known=False):
        if last_known:
            device = self.shared_state.values.get("device") or None
            cache = JDPackageCache(device, last_known=True)
            snapshot = _snapshot(device, cache, advance)
            if cache.stale:
                # Never mix a partial read with the last complete one.
                return _snapshot(None, JDPackageCache(None, last_known=True), False)
            cache.remember()
            return snapshot
        if cache is None:
            device = self._device()
            if not device:
                return Snapshot([], [], available=False)
            cache = JDPackageCache(device)
        return _snapshot(cache.device, cache, advance)

    def contains(self, package_id):
        from quasarr.downloads.backends import mixed_mode

        if mixed_mode(self.shared_state):
            # An unreachable JDownloader still holds the jobs it last reported.
            snapshot = self.snapshot(advance=False, last_known=True)
        else:
            snapshot = self.shared_state.run_device_request(
                "load package state for duplicate detection",
                lambda device: self.snapshot(
                    advance=False, cache=JDPackageCache(device, strict=True)
                ),
            )
        return snapshot is not None and any(
            row["nzo_id"] == package_id for row in snapshot.queue + snapshot.history
        )

    def remove(
        self,
        package_id,
        delete_files=True,
        missing_ok=False,
        title=None,
        local_rows=(),
    ):
        device = self._device()
        if not device:
            return False
        # A failed read must not look like an empty queue.
        cache = JDPackageCache(device, last_known=True)
        # A split download is only gone once each of its packages is.
        snapshot = _snapshot(device, cache, advance=False, join=False)
        if not snapshot.available:
            info(
                translate(
                    "Could not read JDownloader to delete package {package_id}",
                    package_id=package_id,
                )
            )
            return False
        # The title only counts when no package anywhere has the ID.
        matches = _matching_rows(
            [*local_rows, *snapshot.queue, *snapshot.history], package_id, title
        )
        if not matches:
            absent = missing_ok and all(
                row.get("uuid")
                for row in [*cache.linkgrabber_packages, *cache.downloader_packages]
            )
            info(
                translate(
                    "Package {package_id} already absent; delete treated as complete",
                    package_id=package_id,
                )
                if absent
                else translate(
                    "Failed to delete package {package_id} - not found by ID or Title",
                    package_id=package_id,
                )
            )
            return absent

        # A package can appear in both lists during promotion. Each native
        # operation still needs to target only the identified package.
        results = []
        seen = set()
        mode = "REMOVE_LINKS_AND_DELETE_FILES" if delete_files else "REMOVE_LINKS_ONLY"
        for package in matches:
            if package.get("type") in ("protected", "failed"):
                results.append(_delete_local_records(self.shared_state, [package]))
                continue
            package_uuid = package.get("uuid")
            if not package_uuid:
                results.append(False)
                continue
            if package_uuid in seen:
                continue
            seen.add(package_uuid)
            results.append(self._remove_native(device, cache, package, mode))
        return all(results)

    @staticmethod
    def _remove_native(device, cache, package, mode):
        package_uuid = package["uuid"]
        for name, api, links in (
            ("linkgrabber", device.linkgrabber, cache.linkgrabber_links),
            ("downloader", device.downloads, cache.downloader_links),
        ):
            link_ids = (
                get_links_matching_package_uuid(package, links)
                if package.get("type") == name
                else []
            )
            try:
                api.cleanup("DELETE_ALL", mode, "SELECTED", link_ids, [package_uuid])
            except Exception as e:
                debug(translate("delete_package: JDownloader cleanup failed: {e}", e=e))

        # Cleanup is asynchronous, and JDownloader can finish it after the request
        # timed out. Only the package lists tell, both read in the same pass.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            lg_gone = _package_absent(device.linkgrabber.query_packages, package_uuid)
            dl_gone = _package_absent(device.downloads.query_packages, package_uuid)
            if lg_gone and dl_gone:
                info(
                    translate(
                        "Deleted package <y>{deleted_title}</y> from JDownloader",
                        deleted_title=package.get("filename")
                        or package.get("name")
                        or "Unknown",
                    )
                )
                return True
            time.sleep(0.5)

        info(
            translate(
                "Verification failed: Package {deleted_title} still exists in JDownloader",
                deleted_title=package.get("filename")
                or package.get("name")
                or "Unknown",
            )
        )
        return False

    def health(self):
        from quasarr.downloads.backends.lifecycle import jd_health

        return jd_health(self.shared_state)
