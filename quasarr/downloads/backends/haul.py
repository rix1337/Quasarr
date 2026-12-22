"""Submit, reconcile and clean up jobs on a configured Haul instance."""

import sqlite3
import threading
import time

from quasarr.downloads.backends import haul_store
from quasarr.downloads.backends.contract import Snapshot, Submission
from quasarr.downloads.backends.haul_http import (
    HaulHTTP,
    HaulReadError,
    normalize_root,
    normalize_url,
    validate_config,
)
from quasarr.downloads.backends.haul_paths import (
    SOURCE,
    JobFiles,
    archive_name,
    choose_mirror,
    links_resolved,
    map_path,
    owned_package,
    package_views,
    positive_int,
    target_dir,
    valid_urls,
)
from quasarr.downloads.packages.presentation import history_slot, queue_slot
from quasarr.i18n import LogMessage, translate
from quasarr.providers.log import info, warn
from quasarr.storage.categories import get_download_category_from_package_id

__all__ = [
    "HaulBackend",
    "forget_receipt",
    "has_jobs",
    "normalize_root",
    "normalize_url",
    "owns",
    "validate_config",
]

# Hosters without a link check stay unknown. Start their links unchecked after this.
LINK_CHECK_TIMEOUT = 120

forget_receipt = haul_store.forget_receipt
# Records of the last successful read, for the native API during an outage.
_last_known_lock = threading.Lock()
_last_known = {}
_NOT_CREATED = {401, 403, 413, 415, 422}
_DOWNLOAD_STATES = {
    "collected",
    "crawling",
    "queued",
    "resolving",
    "downloading",
    "paused",
    "finished",
    "failed",
}


def has_jobs(shared_state):
    return bool(haul_store.jobs(shared_state))


def owns(shared_state, package_id, include_removed=False):
    return bool(
        package_id and haul_store.jobs(shared_state, package_id, include_removed)
    )


def _unknown():
    return Submission("unknown", LogMessage("Haul submission is pending confirmation."))


class HaulBackend:
    def __init__(self, shared_state, config):
        self.shared_state = shared_state
        self.config = config
        self.http = HaulHTTP(config, shared_state.values.get("user_agent"))
        self.instance = (
            self.http.url,
            normalize_root(config.get("done_dir")),
            normalize_root(config.get("import_root")),
        )

    def health(self):
        return self.http.validate(self.config)

    def _owns_instance(self, job):
        return self.instance == (
            job["url"],
            job["done_dir"],
            job["import_root"],
        ) and job["target_dir"] == target_dir(job["package_id"], job["title"])

    def _job(self, package_id, include_removed=False):
        if not package_id:
            return None
        rows = haul_store.jobs(self.shared_state, package_id, include_removed)
        return rows[0] if rows else None

    def _packages(self):
        return package_views(self.http)

    def _change(self, job, state, native_id=None, delete_files=False):
        return haul_store.transition(
            self.shared_state, job, state, native_id, delete_files
        )

    def submit(self, request):
        if not haul_store.dbfile(self.shared_state):
            return Submission(
                "unavailable", LogMessage("Haul job storage is unavailable.")
            )
        try:
            result = self._submit(request)
        except sqlite3.Error:
            result = Submission(
                "unavailable", LogMessage("Haul job storage is unavailable.")
            )
        if result.status == "accepted":
            info(translate("Haul accepted <y>{title}</y>", title=request.title))
        elif result.status == "unknown":
            info(
                translate(
                    "Haul has not confirmed <y>{title}</y> yet. Quasarr keeps checking.",
                    title=request.title,
                )
            )
        else:
            warn(
                translate(
                    "Haul did not take <y>{title}</y>: {reason}",
                    title=request.title,
                    reason=result.reason.localized,
                )
            )
        return result

    def _submit(self, request):
        job = self._job(request.package_id, include_removed=True)
        if job is not None and job["state"] != "removed":
            return Submission("accepted") if job["state"] == "attached" else _unknown()
        urls = valid_urls(request.urls)
        if not urls:
            return Submission(
                "rejected",
                LogMessage("The release contains no valid download links."),
            )
        target = target_dir(request.package_id, request.title)
        preflight = self._preflight(target)
        # Settings and claims share this lock. Recheck after network reads so
        # switching instances or submitting in another worker cannot race us.
        with haul_store.selection_lock:
            job = self._job(request.package_id, include_removed=True)
            if job is not None and job["state"] != "removed":
                return (
                    Submission("accepted") if job["state"] == "attached" else _unknown()
                )
            if self.shared_state.values.get("configfile"):
                from quasarr.downloads.backends.config import (
                    haul_config,
                    selected_backend,
                )

                if (
                    selected_backend(self.shared_state) != "haul"
                    or haul_config(self.shared_state) != self.config
                ):
                    return Submission(
                        "unavailable",
                        LogMessage("Haul configuration changed. Try again."),
                    )
            if preflight is not None:
                return preflight
            claim = haul_store.claim(
                self.shared_state,
                request.package_id,
                request.title,
                self.instance,
                target,
            )
            if claim is None:
                return _unknown()
        response = self.http.send(
            "POST",
            "links",
            json={
                "links": "\n".join(urls),
                "packageName": request.title,
                "targetDir": target,
                # Haul checks the links first. A later poll starts one mirror.
                "start": False,
                "source": SOURCE,
                "passwords": request.archive_password,
                "downloadPassword": request.download_password,
            },
        )
        if response is None:
            return _unknown()
        if response.status_code in _NOT_CREATED:
            try:
                if not haul_store.release(self.shared_state, claim):
                    return _unknown()
            except sqlite3.Error:
                return _unknown()
            return Submission("rejected", LogMessage("Haul rejected the submission."))
        if response.status_code != 200:
            # Haul also returns 400 for internal engine errors. Preserve the
            # intent unless the response definitively precedes the engine.
            return _unknown()
        try:
            body = response.json()
            native_id = body.get("packageId") if isinstance(body, dict) else None
            if positive_int(native_id):
                job = self._job(request.package_id)
                if job is None or job["nonce"] != claim["nonce"]:
                    return _unknown()
                if job["state"] == "claimed":
                    if not self._change(job, "claimed", native_id):
                        return _unknown()
                    job = self._job(request.package_id)
                if (
                    job is not None
                    and job["nonce"] == claim["nonce"]
                    and owned_package(job, self._packages()) is not None
                ):
                    if job["state"] == "attached" and job["native_id"] == native_id:
                        return Submission("accepted")
                    if job["state"] == "claimed" and self._change(job, "attached"):
                        return Submission("accepted")
        except (ValueError, HaulReadError, sqlite3.Error):
            pass
        return _unknown()

    def _preflight(self, target):
        health = self.health()
        if not health["ready"] or health["done_dir"] != self.instance[1]:
            return Submission(
                "unavailable",
                health["reason"] or LogMessage("Haul setup is incomplete."),
            )
        intent = {"native_id": None, "target_dir": target}
        try:
            if (
                owned_package(intent, self._packages()) is not None
                or JobFiles(self.http, self.instance[1]).job_folder(target) is not None
            ):
                return Submission(
                    "rejected", LogMessage("The Haul output folder is already in use.")
                )
        except HaulReadError:
            return Submission(
                "unavailable", LogMessage("Could not verify the Haul output folder.")
            )
        return None

    def snapshot(self, advance=True):
        jobs = haul_store.jobs(self.shared_state)
        rows = _Rows()
        if not jobs:
            return Snapshot(rows.queue, rows.history)
        available = self.health()["ready"]
        packages = []
        if available:
            try:
                packages = self._packages()
            except HaulReadError:
                available = False
        files = JobFiles(self.http, self.instance[1])
        for job in jobs:
            if job["state"].startswith("removing_"):
                rows.wait(job, LogMessage("Removal pending"))
            elif not available or not self._owns_instance(job):
                rows.unavailable(job)
            else:
                self._snapshot_job(job, packages, advance, rows, files)
        if available:
            rows.remember()
        return Snapshot(rows.queue, rows.history, available, records=rows.records)

    def _snapshot_job(self, job, packages, advance, rows, files):
        try:
            package = owned_package(job, packages)
            if package is None:
                rows.wait(job, LogMessage("Awaiting Haul confirmation"))
                return
            if job["state"] == "claimed":
                if not advance or not self._change(job, "attached", package["id"]):
                    rows.wait(job, LogMessage("Awaiting Haul confirmation"))
                    return
            if package["collector"]:
                self._collect(job, package, advance, rows)
                return
            self._progress(job, package, rows, files)
        except HaulReadError:
            rows.unavailable(
                job, LogMessage("Haul ownership or output could not be verified")
            )

    def _collect(self, job, package, advance, rows):
        """Start one complete mirror once Haul has checked the links."""
        chosen = self._choose(job, package)
        if chosen is not None and not chosen:
            rows.finish(
                job,
                failure=LogMessage("No hoster has all files of this release."),
                stage="link_collection",
            )
            return
        if chosen and advance:
            self._start(job)
        rows.wait(job, LogMessage("Checking links"))

    @staticmethod
    def _choose(job, package):
        downloads = package["downloads"]
        if not all(_link_is_valid(d, package["id"]) for d in downloads):
            return None
        timed_out = time.time() - job["submitted_at"] >= LINK_CHECK_TIMEOUT
        if not links_resolved(downloads, timed_out):
            return None
        return choose_mirror(downloads)

    def _start(self, job):
        # Shared with removal: a poll must never start a package being deleted.
        with haul_store.cleanup_lock:
            job = self._job(job["package_id"])
            if job is None or job["state"] != "attached":
                return
            package = owned_package(job, self._packages())
            if package is None or not package["collector"]:
                return
            chosen = self._choose(job, package)
            if not chosen:
                return
            for download in package["downloads"]:
                if download["id"] not in chosen:
                    self.http.send("DELETE", f"downloads/{download['id']}")
            package = owned_package(job, self._packages())
            if (
                package is not None
                and package["collector"]
                and {download["id"] for download in package["downloads"]} == chosen
            ):
                self.http.send("POST", f"packages/{package['id']}/start")
                info(
                    translate(
                        "Starting <y>{title}</y> in Haul with {count} links",
                        title=job["title"],
                        count=len(chosen),
                    )
                )

    def _progress(self, job, package, rows, files):
        downloads = package["downloads"]
        if not downloads or not all(
            _download_is_valid(download, package["id"]) for download in downloads
        ):
            rows.wait(job, LogMessage("Awaiting Haul progress"))
            return
        states = {download["status"] for download in downloads}
        loaded = sum(download["bytesDone"] for download in downloads)
        sizes = [download.get("size") for download in downloads]
        total = None if None in sizes else sum(sizes)
        extract = package.get("extract")
        archive = extract is not None or any(
            archive_name(download["name"]) for download in downloads
        )
        failure = _failure(package, downloads, states)
        if failure:
            rows.finish(job, loaded, archive, failure)
            return
        label, state, stage = LogMessage("Queued"), "queued", "downloading"
        if extract in {"pending", "running"} or (
            archive and extract is None and states == {"finished"}
        ):
            label, state, stage = LogMessage("Extracting"), "extracting", "extraction"
        elif "downloading" in states:
            label, state = LogMessage("Downloading"), "downloading"
        elif "paused" in states:
            label, state = LogMessage("Paused"), "paused"
        elif any(download.get("retryAt") is not None for download in downloads):
            label = LogMessage("Waiting to retry")
        elif states == {"finished"}:
            label = LogMessage("Awaiting output")
            state, stage = "extracting", "extraction"
        if (
            loaded > 0
            and all(
                d.get("size") is None or d["bytesDone"] >= d["size"] for d in downloads
            )
            and states == {"finished"}
            and (not archive or extract == "done")
            and files.verify_output(job["target_dir"], package, archive)
        ):
            rows.finish(job, loaded, archive)
            return
        rows.wait(job, label, state, stage, total, loaded, archive)

    def remove(self, package_id, delete_files=True):
        try:
            with haul_store.cleanup_lock:
                removed = self._remove(package_id, delete_files)
        except (HaulReadError, sqlite3.Error):
            removed = False
        if removed:
            info(
                translate(
                    "Removed package {package_id} from Haul", package_id=package_id
                )
            )
        else:
            warn(
                translate(
                    "Could not remove package {package_id} from Haul yet",
                    package_id=package_id,
                )
            )
        return removed

    def _remove(self, package_id, delete_files):
        job = self._job(package_id, include_removed=True)
        if job is None:
            return False
        if job["state"] == "removed":
            return True
        if (
            not self._owns_instance(job)
            or not self.http.validate(self.config, require_extraction=False)["ready"]
        ):
            return False
        packages = self._packages()
        package = owned_package(job, packages)
        if job["state"] == "claimed":
            if package is None or not self._change(job, "attached", package["id"]):
                return False
            job = self._job(package_id)
        if job["state"] == "attached" or (delete_files and not job["delete_files"]):
            state = "removing_package" if job["state"] == "attached" else job["state"]
            if not self._change(job, state, delete_files=delete_files):
                return False
            job = self._job(package_id)
        if job["state"] == "removing_package":
            if package is not None:
                # The engine's extraction task may move through several folders.
                # Wait until it has stopped before dropping its durable state.
                if package.get("extract") in {"running", "pending"}:
                    return False
                self.http.send("DELETE", f"packages/{job['native_id']}")
                if owned_package(job, self._packages()) is not None:
                    return False
            state = "removing_files" if job["delete_files"] else "removed"
            if not self._change(job, state):
                return False
            if state == "removed":
                return True
            job = self._job(package_id)
        elif package is not None:
            # A package appeared between attempts. Keep its artifacts intact.
            return False
        return self._remove_files(job)

    def _remove_files(self, job):
        target = job["target_dir"]
        files = JobFiles(self.http, job["done_dir"])
        folder = files.job_folder(target)
        if folder is not None:
            if (
                folder[1]
                or not self.http.validate(self.config, require_extraction=False)[
                    "ready"
                ]
            ):
                return False
            if owned_package(job, self._packages()) is not None:
                return False
            self.http.send("POST", "files/delete", json={"paths": [target]})
            if JobFiles(self.http, job["done_dir"]).job_folder(target) is not None:
                return False
        return self._change(job, "removed")


class _Rows:
    """Each job once as a SABnzbd slot and once as a record for the native API."""

    def __init__(self):
        self.queue, self.history, self.records = [], [], []
        self.failures = {}

    def wait(
        self,
        job,
        label,
        state="queued",
        stage="link_collection",
        total=None,
        loaded=0,
        archive=False,
    ):
        self.queue.append(_queue(job, label, total, loaded, archive))
        self.records.append(_record(job, state, stage, total, loaded, archive))

    def finish(self, job, loaded=0, archive=False, failure="", stage="downloading"):
        row = _history(job, loaded, archive, failure)
        self.history.append(row)
        if failure:
            self.failures[job["package_id"]] = failure
        self.records.append(
            _record(
                job,
                "failed" if failure else "completed",
                stage if failure else "done",
                loaded,
                loaded,
                archive,
                failure,
                None if failure else row["storage"],
            )
        )

    def unavailable(self, job, label=None):
        self.queue.append(_queue(job, label or LogMessage("Haul unavailable")))
        with _last_known_lock:
            known = _last_known.get(job["package_id"])
        self.records.append(known or _record(job, "queued", "link_collection"))

    def remember(self):
        with _last_known_lock:
            for record in self.records:
                known = _last_known.get(record["comment"])
                if (known or {}).get("state") != record["state"]:
                    _log_state(record, self.failures.get(record["comment"]))
            _last_known.clear()
            _last_known.update({row["comment"]: row for row in self.records})


def _log_state(record, failure):
    title, state = record["details"]["name"], record["state"]
    if state == "downloading":
        info(translate("Haul is downloading <y>{title}</y>", title=title))
    elif state == "extracting":
        info(translate("Haul is extracting <y>{title}</y>", title=title))
    elif state == "paused":
        info(translate("Haul paused <y>{title}</y>", title=title))
    elif state == "completed":
        info(translate("Haul finished <y>{title}</y>", title=title))
    elif failure:
        warn(
            translate(
                "Haul could not download <y>{title}</y>: {reason}",
                title=title,
                reason=failure.localized,
            )
        )


def _record(
    job, state, stage, total=None, loaded=0, archive=False, failure="", folder=None
):
    return {
        "type": "downloader",
        "location": "history" if state in ("completed", "failed") else "queue",
        "comment": job["package_id"],
        "uuid": None,
        "error": str(failure) or None,
        "details": {
            "name": job["title"],
            "bytesTotal": total,
            "bytesLoaded": loaded,
            "saveTo": folder,
        },
        "is_archive": archive,
        "extraction_ok": archive and state == "completed",
        "state": state,
        "stage": stage,
    }


def _link_is_valid(download, native_id):
    return (
        _download_is_valid(download, native_id)
        and positive_int(download.get("id"))
        and isinstance(download.get("url"), str)
    )


def _download_is_valid(download, native_id):
    return (
        isinstance(download, dict)
        and download.get("packageId") == native_id
        and isinstance(download.get("status"), str)
        and download["status"] in _DOWNLOAD_STATES
        and isinstance(download.get("name"), str)
        and bool(download["name"])
        and type(download.get("bytesDone")) is int
        and download["bytesDone"] >= 0
        and (
            download.get("size") is None
            or (type(download["size"]) is int and download["size"] >= 0)
        )
        and (download.get("subdir") is None or isinstance(download["subdir"], str))
    )


def _failure(package, downloads, states):
    # Native errors can contain URLs, passwords or filesystem paths.
    if package.get("extract") == "failed":
        error = package.get("extractError")
        error = error.lower() if isinstance(error, str) else ""
        if "password" in error:
            return LogMessage("Haul extraction failed. Check the archive password.")
        if "volume" in error:
            return LogMessage("Haul extraction failed. Check the archive volumes.")
        return LogMessage("Haul extraction failed.")
    if "failed" in states:
        if any(download.get("online") == "offline" for download in downloads):
            return LogMessage("A required Haul link is offline.")
        return LogMessage("A required Haul download failed.")
    return ""


def _queue(job, label, total=None, loaded=0, archive=False):
    return queue_slot(
        package_id=job["package_id"],
        title=job["title"],
        phase=label,
        category=get_download_category_from_package_id(job["package_id"]),
        total=total,
        loaded=loaded,
        archive=archive,
        eta="",
        storage="/",
    )


def _history(job, loaded, archive, failure=""):
    return history_slot(
        package_id=job["package_id"],
        title=job["title"],
        category=get_download_category_from_package_id(job["package_id"]),
        size=loaded,
        storage="/"
        if failure
        else map_path(job["import_root"] or job["done_dir"], job["target_dir"]),
        failure=failure,
        archive=archive,
        extraction=("FAILED" if failure else "SUCCESSFUL") if archive else "",
    )
