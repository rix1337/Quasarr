# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json

from quasarr.downloads.packages.jd_status import format_eta
from quasarr.downloads.packages.presentation import history_slot, queue_slot
from quasarr.i18n import translate
from quasarr.providers.log import debug, info, trace
from quasarr.providers.statistics import StatsHelper
from quasarr.storage.categories import get_download_category_from_package_id


def _local_records(shared_state):
    packages = []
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
            except (json.JSONDecodeError, KeyError, TypeError) as e:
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
            except (AttributeError, json.JSONDecodeError, KeyError, TypeError) as e:
                debug(
                    translate(
                        "Failed to parse failed package {package_id}: {e}",
                        package_id=package_id,
                        e=e,
                    )
                )
    return packages


def _local_packages(shared_state):
    return _format_rows(_local_records(shared_state))


def _format_rows(packages):
    downloads = {"queue": [], "history": []}
    for package in packages:
        details = package["details"]
        kind = package["type"]
        package_id = package.get("package_id") or package.get("comment")
        native_id = package.get("uuid")
        category = get_download_category_from_package_id(package_id)
        title = details.get("title" if kind == "protected" else "name", "unknown")
        archive = package.get("is_archive", False)
        if package["location"] == "queue":
            eta = None
            loaded = 0
            try:
                total = int(details.get("bytesTotal", 0))
            except (TypeError, ValueError):
                total = 0
            if kind == "linkgrabber":
                phase = "Linkgrabber"
            elif kind == "downloader":
                loaded = int(details.get("bytesLoaded", 0))
                if details.get("eta") is None:
                    phase = "Paused"
                else:
                    eta = format_eta(int(details["eta"]))
                    phase = "Extracting" if loaded >= total else "Downloading"
            else:
                phase = "CAPTCHA not solved!"

            if package_id or native_id:
                downloads["queue"].append(
                    queue_slot(
                        package_id=package_id,
                        native_id=native_id,
                        title=title,
                        phase=phase,
                        category=category,
                        total=total,
                        loaded=loaded,
                        eta=eta,
                        kind=kind,
                        storage=details.get("saveTo", ""),
                        archive=archive,
                        size_mb=details.get("size_mb") if kind == "protected" else None,
                        index=len(downloads["queue"]),
                    )
                )
            else:
                debug(
                    translate(
                        "Skipping queue package without package_id or uuid: {name}",
                        name=title,
                    )
                )
        elif package["location"] == "history":
            try:
                size = int(details.get("bytesLoaded", 0)) or int(
                    details.get("bytesTotal", 0)
                )
            except (TypeError, ValueError):
                size = 0
            downloads["history"].append(
                history_slot(
                    package_id=package_id,
                    native_id=native_id,
                    title=title,
                    category=category,
                    size=size,
                    storage=details.get("saveTo", "/"),
                    failure=package.get("error"),
                    archive=archive,
                    kind=kind,
                    extraction="SUCCESSFUL"
                    if package.get("extraction_ok")
                    else "RUNNING"
                    if archive
                    else "",
                )
            )
        else:
            info(
                translate(
                    "Invalid package location {location}", location=package["location"]
                )
            )
    return downloads


def _snapshots(shared_state, advance, last_known=False):
    from quasarr.downloads.backends import active_backends, mixed_mode

    # Next to Haul, an unreachable JDownloader neither blocks the queue nor drops
    # its jobs from it. On its own, the legacy API waits for JDownloader.
    keep_jd_jobs = last_known or mixed_mode(shared_state)
    return [
        (
            name,
            backend.snapshot(advance=advance, last_known=True)
            if name == "jdownloader" and keep_jd_jobs
            else backend.snapshot(advance=advance),
        )
        for name, backend in active_backends(shared_state)
    ]


def collect_packages(shared_state, auto_start=True):
    """Collect package records for the native API without waiting for a downloader.

    A downloader that cannot be read answers with its last known records and is
    listed in "unread". Nothing is started or removed based on those.
    """
    records = _local_records(shared_state)
    snapshots = _snapshots(shared_state, auto_start, last_known=True)
    haul_ids = {
        record["comment"]
        for name, snapshot in snapshots
        if name == "haul"
        for record in snapshot.records
    }
    records = [
        record
        for record in records
        if (record.get("package_id") or record.get("comment")) not in haul_ids
    ]
    for name, snapshot in snapshots:
        for record in snapshot.records:
            package_id = record.get("comment")
            if name != "haul" and package_id in haul_ids:
                continue
            records.append(record)
            if snapshot.available and record.get("error"):
                failed_id = package_id or record.get("uuid")
                if failed_id:
                    StatsHelper(shared_state).record_failed_package(failed_id)
    return {
        "packages": records,
        "unread": [name for name, snapshot in snapshots if not snapshot.available],
    }


def get_packages(shared_state, auto_start=True):
    """Merge Quasarr records with the snapshots of backends that own jobs."""
    downloads = _local_packages(shared_state)
    downloads["linkgrabber"] = {"is_collecting": False, "is_stopped": True}
    snapshots = _snapshots(shared_state, auto_start)
    haul_ids = {
        row["nzo_id"]
        for name, snapshot in snapshots
        if name == "haul"
        for row in snapshot.queue + snapshot.history
    }
    for section in ("queue", "history"):
        downloads[section] = [
            row for row in downloads[section] if row["nzo_id"] not in haul_ids
        ]

    for name, snapshot in snapshots:
        if not snapshot.available:
            downloads.setdefault("unavailable_backends", []).append(name)
        if snapshot.linkgrabber is not None:
            downloads["linkgrabber"] = snapshot.linkgrabber
        for section in ("queue", "history"):
            for row in getattr(snapshot, section):
                package_id = row["nzo_id"]
                if name != "haul" and package_id in haul_ids:
                    continue
                downloads[section].append(row)
                if (
                    auto_start
                    and section == "history"
                    and row["status"] == "Failed"
                    and package_id
                ):
                    StatsHelper(shared_state).record_failed_package(package_id)

    for index, row in enumerate(downloads["queue"]):
        row["index"] = index
    return downloads


def _matching_rows(rows, package_id):
    return [row for row in rows if str(row.get("nzo_id", "")) == str(package_id)]


def _delete_local_records(shared_state, rows):
    ids = {row["nzo_id"] for row in rows if row.get("nzo_id")}
    success = bool(ids)
    for db_id in ids:
        for table in ("protected", "failed"):
            db = shared_state.get_db(table)
            try:
                db.delete(db_id)
            except Exception as e:
                debug(
                    translate(
                        "delete_package: Local package delete exception: {e}", e=e
                    )
                )
            if db.retrieve(db_id):
                success = False
    return success


def delete_package(shared_state, package_id, missing_ok=False, delete_files=True):
    """Delete local records and dispatch native cleanup to the owning backend."""
    from quasarr.downloads.backends import backend_for, owner_for_delete

    if not package_id:
        return False
    try:
        owner = owner_for_delete(shared_state, package_id)
        local = _local_packages(shared_state)
        exact_local = _matching_rows(local["queue"] + local["history"], package_id)
        if owner == "haul":
            if not backend_for(shared_state, owner).remove(
                package_id, delete_files=delete_files
            ):
                return False
            return (
                _delete_local_records(shared_state, exact_local)
                if exact_local
                else True
            )
        if owner is None:
            return (
                _delete_local_records(shared_state, exact_local)
                if exact_local
                else False
            )

        removed = backend_for(shared_state, owner).remove(
            package_id, delete_files=delete_files, missing_ok=missing_ok
        )
        if exact_local:
            return _delete_local_records(shared_state, exact_local) or removed
        return removed
    except Exception as e:
        debug(
            translate(
                "delete_package: Exception during deletion: {type_name}: {e}",
                type_name=type(e).__name__,
                e=e,
            )
        )
        return False
