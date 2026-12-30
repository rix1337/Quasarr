"""Submit, reconcile and clean up jobs on a configured Haul instance."""

import sqlite3
import threading
import time

from filelock import Timeout

from quasarr.downloads.backends.contract import Snapshot, Submission
from quasarr.downloads.backends.haul_http import (
    HaulHTTP,
    HaulReadError,
    validate_config,
)
from quasarr.downloads.backends.haul_packages import (
    SOURCE,
    JobFiles,
    PackageIndex,
    archive_name,
    owned_package,
    package_views,
    positive_int,
)
from quasarr.downloads.backends.job_rows import JobRows
from quasarr.downloads.backends.job_store import MISSING_TIMEOUT, JobStore, Observations
from quasarr.downloads.backends.links import choose_mirror, links_resolved, valid_urls
from quasarr.downloads.backends.locations import (
    is_release_folder,
    normalize_root,
    release_folder,
)
from quasarr.i18n import LogMessage, translate
from quasarr.providers.log import error, info, warn
from quasarr.storage.categories import get_download_category_from_package_id

__all__ = [
    "HaulBackend",
    "drop_removals",
    "forget_receipt",
    "has_jobs",
    "holds_server",
    "jobs",
    "owns",
    "removing",
    "validate_config",
]

# Hosters without a link check stay unknown. Start their links unchecked after this.
LINK_CHECK_TIMEOUT = 120
# A submission without an answer that Haul does not list by then never arrived.
CLAIM_TIMEOUT = 120

haul_store = JobStore("haul_downloads", "haul-cleanup", ("url", "done_dir"))
forget_receipt = haul_store.forget_receipt
owns = haul_store.owns
removing = haul_store.removing
holds_server = haul_store.holds_server
jobs = haul_store.jobs
drop_removals = haul_store.drop_removals
_last_known = {}
_observed = Observations()
# What downloads without a user need, whatever the user chose for other packages.
_EXTRACTION = {
    "autoExtract": True,
    "deleteArchives": True,
    "removeArchiveDownloads": False,
    "askArchivePassword": False,
}
_NOT_CREATED = {401, 403, 413, 415, 422}
_VOLUME_ERRORS = ("server_extract_partsMissing", "server_extract_notDownloaded")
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


class _MalformedDownloads(Exception):
    """Haul listed downloads of a job in a form Quasarr cannot read."""


def has_jobs(shared_state):
    return bool(haul_store.jobs(shared_state))


def _unknown():
    return Submission("unknown", LogMessage("Haul submission is pending confirmation."))


def _existing(job):
    if job["state"].startswith("removing_"):
        return Submission.removal_pending()
    return Submission("accepted") if job["state"] == "attached" else _unknown()


class _Starter:
    """Start packages one after another beside the polls, which the apps wait for.

    Dropping the other mirrors takes one request per link.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}
        self._thread = None

    def add(self, backend, job):
        with self._lock:
            if job["nonce"] in self._jobs:
                return
            if self._thread is None:
                thread = threading.Thread(
                    target=self._run, name="haul-starts", daemon=True
                )
                thread.start()
                self._thread = thread
            self._jobs[job["nonce"]] = backend, job

    def _run(self):
        while True:
            with self._lock:
                if not self._jobs:
                    self._thread = None
                    return
                nonce, (backend, job) = next(iter(self._jobs.items()))
            try:
                backend._start(job)
            except (HaulReadError, sqlite3.Error):
                # The next poll reports what it reads and starts the job again.
                pass
            except Exception as e:
                error(translate("Error starting downloads: {e}", e=e))
            finally:
                with self._lock:
                    del self._jobs[nonce]
            # Waiting removals look for the lock every 50 ms. Let them go first.
            time.sleep(0.1)


_starter = _Starter()


class HaulBackend:
    def __init__(self, shared_state, config):
        self.shared_state = shared_state
        self.config = config
        self.http = HaulHTTP(config, shared_state.values.get("user_agent"))
        self.instance = (
            self.http.url,
            normalize_root(config.get("done_dir")),
        )

    def health(self):
        return self.http.validate(self.config)

    def _owns_instance(self, job):
        return self.instance == tuple(
            job[name] for name in haul_store.instance
        ) and is_release_folder(job["target_dir"])

    def _job(self, package_id, include_removed=False):
        if not package_id:
            return None
        rows = haul_store.jobs(self.shared_state, package_id, include_removed)
        return rows[0] if rows else None

    def _refresh(self, job, include_removed=False):
        """The job as stored now. A later grab of the same release is another job."""
        current = self._job(job["package_id"], include_removed)
        if current is None or current["nonce"] != job["nonce"]:
            return None
        return current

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
        from quasarr.downloads.backends import existing_submission

        job = self._job(request.package_id, include_removed=True)
        if job is not None and job["state"] != "removed":
            return _existing(job)
        urls = valid_urls(request.urls)
        if not urls:
            return Submission(
                "rejected",
                LogMessage("The release contains no valid download links."),
            )
        preflight, taken = self._preflight(), set()
        if preflight is None:
            try:
                taken = self._folders_in_use()
            except HaulReadError:
                preflight = Submission("unavailable", LogMessage("Haul unavailable"))
        # Settings and claims share this lock. Recheck after network reads so
        # switching instances or submitting in another worker cannot race us.
        with haul_store.selection_lock:
            job = self._job(request.package_id, include_removed=True)
            if job is not None and job["state"] != "removed":
                return _existing(job)
            # A parallel grab may have used another downloader before a switch.
            existing = existing_submission(
                self.shared_state, request.package_id, skip="haul"
            )
            if existing is not None:
                return existing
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
            taken.update(
                job["target_dir"]
                for job in haul_store.jobs(self.shared_state, include_removed=True)
                # A removed job that Haul never confirmed may still arrive.
                if job["state"] != "removed" or job["native_id"] is None
            )
            claim = haul_store.claim(
                self.shared_state,
                request.package_id,
                request.title,
                self.instance,
                release_folder(request.title, taken),
            )
            if claim is None:
                return _unknown()
        category = get_download_category_from_package_id(request.package_id)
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
                "category": None if category == "not_quasarr" else category,
                "externalId": request.package_id,
                "passwords": request.archive_password,
                "downloadPassword": request.download_password,
                **_EXTRACTION,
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

    def _folders_in_use(self):
        """Folders with files, also kept or foreign ones, and those of listed packages."""
        used = set(JobFiles(self.http, self.instance[1]).children("Quasarr"))
        for package in self._packages():
            used.add("/".join(package["targetDir"].split("/")[:2]))
        return used

    def snapshot(self, advance=True):
        jobs = haul_store.jobs(self.shared_state)
        rows = JobRows(jobs, _last_known, LogMessage("Haul unavailable"), _log_state)
        _observed.keep(jobs)
        if not jobs:
            return Snapshot(rows.queue, rows.history, not self._known_offline())
        # Running jobs stay readable whatever the options for new ones are.
        available = self.http.validate(self.config, require_extraction=False)["ready"]
        packages = PackageIndex([])
        if available:
            try:
                packages = PackageIndex(self._packages())
            except HaulReadError:
                available = False
        complete = available
        for job in jobs:
            if job["state"].startswith("removing_"):
                # A start may hold the lock for long. A later poll finishes this then.
                if not (advance and available and self._resume_removal(job, timeout=0)):
                    rows.wait(job, LogMessage("Removal pending"))
            elif job["finished_size"] is not None:
                # Verified once. Clearing finished packages in Haul is fine.
                rows.completed(job)
            elif not available or not self._owns_instance(job):
                _restart_waits(job)
                rows.unavailable(job)
            else:
                try:
                    self._snapshot_job(job, packages, advance, rows)
                except _MalformedDownloads:
                    _restart_waits(job)
                    rows.unavailable(job)
                    complete = False
        if available:
            rows.remember()
        return Snapshot(rows.queue, rows.history, complete, records=rows.records)

    def _known_offline(self):
        """Whether the last health check failed. Without jobs nothing else is read."""
        health = self.shared_state.values.get("haul_health")
        return (
            isinstance(health, dict)
            and bool(health.get("configured"))
            and health.get("reachable") is False
        )

    def _snapshot_job(self, job, packages, advance, rows):
        try:
            package = packages.owned(job)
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
            valid = _link_is_valid if package["collector"] else _download_is_valid
            if not all(valid(row, package["id"]) for row in package["downloads"]):
                raise _MalformedDownloads()
            if package["collector"]:
                self._collect(job, package, advance, rows)
                return
            self._progress(job, package, advance, rows)
        except HaulReadError:
            _restart_waits(job)
            rows.unavailable(
                job, LogMessage("The Haul package could not be identified")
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
            _starter.add(self, job)
        rows.wait(job, LogMessage("Checking links"))

    @staticmethod
    def _choose(job, package):
        downloads = package["downloads"]
        if not all(_link_is_valid(d, package["id"]) for d in downloads):
            return None
        waited = time.time() - job["submitted_at"] - _crawl_seconds(package)
        timed_out = waited >= LINK_CHECK_TIMEOUT
        if not links_resolved(downloads, timed_out):
            return None
        return choose_mirror(downloads)

    def _start(self, job):
        # Shared with removal: a poll must never start a package being deleted.
        with haul_store.cleanup_lock:
            job = self._refresh(job)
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
                    path = f"downloads/{download['id']}"
                    response = self.http.send("DELETE", path)
                    if response is None or response.status_code >= 500:
                        # The next poll goes on. A link that alone stays behind
                        # could pass for a complete mirror.
                        return
            package = owned_package(job, self._packages())
            if (
                package is not None
                and package["collector"]
                and {download["id"] for download in package["downloads"]} == chosen
            ):
                response = self.http.send("POST", f"packages/{package['id']}/start")
                if response is None or not 200 <= response.status_code < 300:
                    return
                info(
                    translate(
                        "Starting <y>{title}</y> in Haul with {count} links",
                        title=job["title"],
                        count=len(chosen),
                    )
                )

    def _progress(self, job, package, advance, rows):
        downloads, status = package["downloads"], package["status"]
        loaded = sum(download["bytesDone"] for download in downloads)
        sizes = [download.get("size") for download in downloads]
        total = None if None in sizes else sum(sizes)
        extract = package.get("extract")
        archive = extract is not None or any(
            archive_name(download["name"]) for download in downloads
        )
        failure = ""
        if status == "failed":
            failure = _failure(package)
        elif status == "finished" and archive and extract != "done":
            failure = LogMessage("Haul did not extract the archive.")
        if failure:
            rows.finish(job, loaded, archive, failure, total=total)
            return
        if status == "finished":
            if advance:
                haul_store.record(
                    self.shared_state,
                    job,
                    finished_size=loaded,
                    finished_archive=archive,
                )
            rows.finish(job, loaded, archive)
            return
        label, state, stage = LogMessage("Queued"), "queued", "downloading"
        if status == "extracting":
            label, state, stage = LogMessage("Extracting"), "extracting", "extraction"
        elif status == "downloading":
            label, state = LogMessage("Downloading"), "downloading"
        elif status == "paused":
            label, state = LogMessage("Paused"), "paused"
        elif any(download.get("retryAt") is not None for download in downloads):
            label = LogMessage("Waiting to retry")
        rows.wait(job, label, state, stage, total, loaded, archive, package.get("eta"))

    def remove(self, package_id, delete_files=True):
        try:
            # Read before waiting for the lock: only this job was meant.
            job = self._job(package_id, include_removed=True)
            with haul_store.cleanup_lock:
                removed = job is not None and self._remove(job, delete_files)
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

    def retry_removal(self, job):
        """Retry a pending removal, but leave a newer job of the release alone."""
        return self._resume_removal(job)

    def _resume_removal(self, job, timeout=-1):
        """Finish a removal that Haul was too busy for, or could not be asked for."""
        try:
            with haul_store.cleanup_lock.acquire(timeout=timeout):
                removed = self._remove(job, False)
        except (HaulReadError, sqlite3.Error, Timeout):
            return False
        if removed:
            info(
                translate(
                    "Removed package {package_id} from Haul",
                    package_id=job["package_id"],
                )
            )
        return removed

    def _remove(self, job, delete_files):
        while True:
            job = self._refresh(job, include_removed=True)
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
            active = job["state"] in ("claimed", "attached")
            if not active and (job["delete_files"] or not delete_files):
                break
            # The grab changes the job too. Start over with fresh reads if it was
            # faster, so that no removal gets lost and no new package is missed.
            state = "removing_package" if active else job["state"]
            native_id = package["id"] if package is not None else None
            if self._change(job, state, native_id, delete_files):
                job = self._refresh(job)
                if job is None:
                    return False
                break
        if packages is None:
            # The next poll that reaches Haul finishes this.
            return False
        if job["state"] == "removing_package":
            if package is None and job["native_id"] is None and _may_still_arrive(job):
                # The package may still show up. Polling removes it then.
                return False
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
            job = self._refresh(job)
            if job is None:
                return False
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


def _restart_waits(job):
    """Outages and unknown reads never count towards a failure."""
    _observed.unchanged_for(job, "missing", None)


def _may_still_arrive(job):
    return time.time() - job["submitted_at"] < CLAIM_TIMEOUT


def _crawl_seconds(package):
    """How long expanding folders took. The links behind them are checked after it."""
    times = [package.get("createdAt")]
    times += [download.get("createdAt") for download in package["downloads"]]
    if not all(type(value) is int for value in times):
        return 0
    return max(0, max(times) - times[0]) / 1000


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
        and isinstance(download.get("mirrors") or [], list)
        and all(
            isinstance(mirror, dict) and isinstance(mirror.get("url"), str)
            for mirror in download.get("mirrors") or ()
        )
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


def _failure(package):
    # Native errors can contain URLs, passwords or filesystem paths.
    if package.get("extract") == "failed":
        error = str(package.get("extractError"))
        if "server_extract_wrongPassword" in error:
            return LogMessage("Haul extraction failed. Check the archive password.")
        if any(key in error for key in _VOLUME_ERRORS):
            return LogMessage("Haul extraction failed. Check the archive volumes.")
        return LogMessage("Haul extraction failed.")
    if any(download.get("online") == "offline" for download in package["downloads"]):
        return LogMessage("A required Haul link is offline.")
    return LogMessage("A required Haul download failed.")
