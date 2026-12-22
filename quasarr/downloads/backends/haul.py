"""Submit, reconcile and clean up jobs on a configured Haul instance."""

import sqlite3
import time

from quasarr.downloads.backends.contract import Snapshot, Submission
from quasarr.downloads.backends.haul_http import (
    HaulHTTP,
    HaulReadError,
    validate_config,
)
from quasarr.downloads.backends.haul_packages import (
    SOURCE,
    JobFiles,
    archive_name,
    owned_package,
    package_views,
    positive_int,
)
from quasarr.downloads.backends.job_rows import JobRows
from quasarr.downloads.backends.job_store import MISSING_TIMEOUT, JobStore, Observations
from quasarr.downloads.backends.links import choose_mirror, links_resolved, valid_urls
from quasarr.downloads.backends.locations import (
    is_job_folder,
    new_job_folder,
    normalize_root,
)
from quasarr.i18n import LogMessage, translate
from quasarr.providers.log import info, warn

__all__ = [
    "HaulBackend",
    "drop_removals",
    "forget_receipt",
    "has_jobs",
    "holds_server",
    "owns",
    "removing",
    "validate_config",
]

# Hosters without a link check stay unknown. Start their links unchecked after this.
LINK_CHECK_TIMEOUT = 120
# A submission without an answer that Haul does not list by then never arrived.
CLAIM_TIMEOUT = 120

haul_store = JobStore(
    "haul_downloads", "haul-cleanup", ("url", "done_dir", "import_root")
)
forget_receipt = haul_store.forget_receipt
owns = haul_store.owns
removing = haul_store.removing
holds_server = haul_store.holds_server
drop_removals = haul_store.drop_removals
_last_known = {}
_observed = Observations()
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
        return self.instance == tuple(
            job[name] for name in haul_store.instance
        ) and is_job_folder(job["target_dir"])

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
        preflight = self._preflight()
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
                new_job_folder("Quasarr/", request.title),
            )
            if claim is None:
                return _unknown()
        response = self.http.send(
            "POST",
            "links",
            json={
                "links": "\n".join(urls),
                "packageName": request.title,
                "targetDir": claim["target_dir"],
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

    def _preflight(self):
        health = self.health()
        if not health["ready"] or health["done_dir"] != self.instance[1]:
            return Submission(
                "unavailable",
                health["reason"] or LogMessage("Haul setup is incomplete."),
            )
        return None

    def snapshot(self, advance=True):
        jobs = haul_store.jobs(self.shared_state)
        rows = JobRows(_last_known, LogMessage("Haul unavailable"), _log_state)
        _observed.keep(jobs)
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
                if not (advance and available and self._resume_removal(job)):
                    rows.wait(job, LogMessage("Removal pending"))
            elif job["finished_size"] is not None:
                # Verified once. Clearing finished packages in Haul is fine.
                rows.completed(job)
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
                if job["state"] == "claimed":
                    waiting = _may_still_arrive(job)
                    failure = LogMessage("Haul never received the release.")
                else:
                    waiting = (
                        _observed.unchanged_for(job, "missing", True) < MISSING_TIMEOUT
                    )
                    failure = LogMessage("The package is no longer in Haul.")
                if waiting:
                    rows.wait(job, LogMessage("Awaiting Haul confirmation"))
                else:
                    rows.finish(job, failure=failure, stage="link_collection")
                return
            _observed.unchanged_for(job, "missing", False)
            if job["state"] == "claimed":
                if not advance or not self._change(job, "attached", package["id"]):
                    rows.wait(job, LogMessage("Awaiting Haul confirmation"))
                    return
            if package["collector"]:
                self._collect(job, package, advance, rows)
                return
            self._progress(job, package, advance, rows, files)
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

    def _progress(self, job, package, advance, rows, files):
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
            if advance:
                haul_store.record(
                    self.shared_state,
                    job,
                    finished_size=loaded,
                    finished_archive=archive,
                )
            rows.finish(job, loaded, archive)
            return
        eta = None
        if state == "downloading":
            eta = _observed.seconds_left(job, loaded, total)
        else:
            _observed.stopped(job)
        rows.wait(job, label, state, stage, total, loaded, archive, eta)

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

    def _resume_removal(self, job):
        """Finish a removal that Haul was too busy for, or could not be asked for."""
        try:
            with haul_store.cleanup_lock:
                removed = self._remove(job["package_id"], False)
        except (HaulReadError, sqlite3.Error):
            return False
        if removed:
            info(
                translate(
                    "Removed package {package_id} from Haul",
                    package_id=job["package_id"],
                )
            )
        return removed

    def _remove(self, package_id, delete_files):
        job = self._job(package_id, include_removed=True)
        if job is None:
            return False
        if job["state"] == "removed":
            return True
        packages = None
        if (
            self._owns_instance(job)
            and self.http.validate(self.config, require_extraction=False)["ready"]
        ):
            try:
                packages = self._packages()
            except HaulReadError:
                pass
        package = owned_package(job, packages or [])
        if job["state"] == "claimed" and package is None and _may_still_arrive(job):
            return False
        active = job["state"] in ("claimed", "attached")
        if active or (delete_files and not job["delete_files"]):
            state = "removing_package" if active else job["state"]
            native_id = package["id"] if package is not None else None
            if not self._change(job, state, native_id, delete_files):
                return False
            job = self._job(package_id)
        if packages is None:
            # The next poll that reaches Haul finishes this.
            return False
        if job["state"] == "removing_package":
            if package is not None:
                # The engine's extraction task may move through several folders.
                # Wait until it has stopped before dropping its durable state.
                if package.get("extract") in {"running", "pending"}:
                    return False
                self.http.send("DELETE", f"packages/{package['id']}")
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


def _may_still_arrive(job):
    return time.time() - job["submitted_at"] < CLAIM_TIMEOUT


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
