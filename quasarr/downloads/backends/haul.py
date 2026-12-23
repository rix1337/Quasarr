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
    "jobs",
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
jobs = haul_store.jobs
drop_removals = haul_store.drop_removals
_last_known = {}
_observed = Observations()
# When this process asked Haul to extract, by the nonce of the job.
_extraction_asked = {}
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
        preflight = self._preflight()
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
        rows = JobRows(jobs, _last_known, LogMessage("Haul unavailable"), _log_state)
        _observed.keep(jobs)
        for nonce in _extraction_asked.keys() - {job["nonce"] for job in jobs}:
            _extraction_asked.pop(nonce, None)
        if not jobs:
            return Snapshot(rows.queue, rows.history, not self._known_offline())
        # Running jobs stay readable whatever the options for new ones are.
        available = self.http.validate(self.config, require_extraction=False)["ready"]
        packages = []
        if available:
            try:
                packages = self._packages()
            except HaulReadError:
                available = False
        files = JobFiles(self.http, self.instance[1])
        complete = available
        for job in jobs:
            if job["state"].startswith("removing_"):
                if not (advance and available and self._resume_removal(job)):
                    rows.wait(job, LogMessage("Removal pending"))
            elif job["finished_size"] is not None:
                # Verified once. Clearing finished packages in Haul is fine.
                rows.completed(job)
            elif not available or not self._owns_instance(job):
                _restart_waits(job)
                rows.unavailable(job)
            else:
                try:
                    self._snapshot_job(job, packages, advance, rows, files)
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
            valid = _link_is_valid if package["collector"] else _download_is_valid
            if not all(valid(row, package["id"]) for row in package["downloads"]):
                raise _MalformedDownloads()
            if package["collector"]:
                self._collect(job, package, advance, rows)
                return
            self._progress(job, package, advance, rows, files)
        except HaulReadError:
            _restart_waits(job)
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
                    self.http.send("DELETE", f"downloads/{download['id']}")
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

    def _progress(self, job, package, advance, rows, files):
        downloads = package["downloads"]
        if not downloads:
            _restart_waits(job)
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
        finished = states == {"finished"}
        skipped = finished and archive and extract is None
        settled = finished and (not archive or extract == "done")
        if not finished:
            # A new download may be extracted again.
            _extraction_asked.pop(job["nonce"], None)
        if not skipped and not settled:
            _restart_waits(job)
        failure = _failure(package, downloads, states)
        verified = False
        if not failure and skipped:
            failure = self._unextracted(job, advance)
        elif not failure and settled:
            verified, failure = self._output(job, package, archive, loaded, files)
        if failure:
            rows.finish(job, loaded, archive, failure, total=total)
            return
        label, state, stage = LogMessage("Queued"), "queued", "downloading"
        if extract in {"pending", "running"} or skipped:
            label, state, stage = LogMessage("Extracting"), "extracting", "extraction"
        elif "downloading" in states:
            label, state = LogMessage("Downloading"), "downloading"
        elif "paused" in states:
            label, state = LogMessage("Paused"), "paused"
        elif any(download.get("retryAt") is not None for download in downloads):
            label = LogMessage("Waiting to retry")
        elif finished:
            label = LogMessage("Awaiting output")
            state, stage = "extracting", "extraction"
        if verified:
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

    @staticmethod
    def _output(job, package, archive, loaded, files):
        """Whether the output is verified, and why it no longer can be."""
        downloads = package["downloads"]
        verdict, seen = files.verify_output(job["target_dir"], package, archive)
        complete = loaded > 0 and all(
            d.get("size") is None or d["bytesDone"] >= d["size"] for d in downloads
        )
        if verdict is None or (verdict and complete):
            _observed.unchanged_for(job, "output", None)
            return bool(verdict), ""
        # Files may still be moved into the folder, so any change starts over.
        progress = (
            package["id"],
            frozenset(seen),
            tuple((d["name"], d["bytesDone"], d.get("size")) for d in downloads),
        )
        if _observed.unchanged_for(job, "output", progress) < MISSING_TIMEOUT:
            return False, ""
        return False, LogMessage(
            "Output files in Haul are missing or have the wrong size."
        )

    def _unextracted(self, job, advance):
        """Ask once for an extraction Haul skipped, as after a restart of Haul."""
        idle = _observed.unchanged_for(job, "unextracted", True)
        asked = _extraction_asked.get(job["nonce"])
        if asked is not None:
            if time.monotonic() - asked >= MISSING_TIMEOUT:
                return LogMessage("Haul did not extract the archive.")
        elif advance and idle >= MISSING_TIMEOUT:
            self._extract(job)
        return ""

    def _extract(self, job):
        # Shared with removal: a poll must never extract a package being deleted.
        with haul_store.cleanup_lock:
            job = self._refresh(job)
            if (
                job is None
                or job["state"] != "attached"
                or job["nonce"] in _extraction_asked
            ):
                return
            package = owned_package(job, self._packages())
            if (
                package is None
                or package["collector"]
                or package["extract"] is not None
                or not package["downloads"]
                or not all(
                    _download_is_valid(download, package["id"])
                    and download["status"] == "finished"
                    for download in package["downloads"]
                )
            ):
                return
            response = self.http.send("POST", f"packages/{package['id']}/extract")
            # Without an answer from Haul itself the next poll asks again.
            if response is not None and (
                response.status_code < 500 and response.status_code != 429
            ):
                _extraction_asked[job["nonce"]] = time.monotonic()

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

    def _resume_removal(self, job):
        """Finish a removal that Haul was too busy for, or could not be asked for."""
        try:
            with haul_store.cleanup_lock:
                removed = self._remove(job, False)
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
    """Outages, unknown reads and progress never count towards a failure."""
    _observed.unchanged_for(job, "missing", None)
    _observed.unchanged_for(job, "output", None)
    _observed.unchanged_for(job, "unextracted", None)
    if job["nonce"] in _extraction_asked:
        _extraction_asked[job["nonce"]] = time.monotonic()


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
        error = error if isinstance(error, str) else ""
        # Haul reports message keys. Older versions and extractors use plain text,
        # which also holds file names, so a key decides first.
        incomplete = any(key in error for key in _VOLUME_ERRORS)
        if "server_extract_wrongPassword" in error or (
            not incomplete
            and "server_extract_noSpace" not in error
            and "password" in error.lower()
        ):
            return LogMessage("Haul extraction failed. Check the archive password.")
        if incomplete or "volume" in error.lower():
            return LogMessage("Haul extraction failed. Check the archive volumes.")
        return LogMessage("Haul extraction failed.")
    if any(
        download["status"] == "collected" and download.get("online") == "offline"
        for download in downloads
    ):
        # Haul leaves these behind when it starts the package.
        return LogMessage("A required Haul link is offline.")
    if "failed" in states:
        if any(download.get("online") == "offline" for download in downloads):
            return LogMessage("A required Haul link is offline.")
        return LogMessage("A required Haul download failed.")
    return ""
