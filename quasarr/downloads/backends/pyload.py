"""Submit, reconcile and remove jobs on a configured pyLoad-ng instance."""

import re
import sqlite3
import time
from urllib.parse import unquote, urlsplit

from quasarr.downloads.backends.contract import Snapshot, Submission
from quasarr.downloads.backends.job_rows import JobRows
from quasarr.downloads.backends.job_store import (
    MISSING_TIMEOUT,
    JobStore,
    Observations,
    time_left,
)
from quasarr.downloads.backends.links import choose_mirror, links_resolved, valid_urls
from quasarr.downloads.backends.locations import new_job_folder, normalize_root
from quasarr.downloads.backends.pyload_http import (
    DOWNLOADING,
    PyloadHTTP,
    PyloadReadError,
    validate_config,
)
from quasarr.i18n import LogMessage, translate
from quasarr.providers.log import info, warn

__all__ = [
    "PyloadBackend",
    "drop_removals",
    "forget_receipt",
    "has_jobs",
    "holds_server",
    "jobs",
    "owns",
    "removing",
    "validate_config",
]

# Few pyLoad plugins check links before the download, and nothing tells which.
# Links without a result start unchecked after this, with the next mirror kept ready.
LINK_CHECK_TIMEOUT = 20
# A grab makes three calls, and each can wait for the rate limit once.
CLAIM_TIMEOUT = 360
# pyLoad starts an extraction shortly after the last download, and reports only
# that one is running. A release with archives is done once it stays idle this long.
EXTRACTION_IDLE_TIME = 30
# pyLoad's API cannot delete files, but pyLoad runs scripts after a package is
# deleted. The one from the help page deletes the files of a package marked so.
DELETE_FILES = "[quasarr-delete]"

_ARCHIVE = re.compile(
    r"\.(?:rar|zip|7z|tar|tgz|tbz2?|taz|gz|gzip|bz2|bzip2|xz|lzma|lha|lzh|xar|z)"
    r"(?:\.\d{3})?$|\.r\d{2,3}$|\.\d{3}$",
    re.IGNORECASE,
)

# pyLoad DownloadStatus values
FINISHED, OFFLINE, ONLINE, QUEUED, SKIPPED, WAITING = 0, 1, 2, 3, 4, 5
TEMP_OFFLINE, STARTING, FAILED, ABORTED, DECRYPTING = 6, 7, 8, 9, 10
PROCESSING = 13
_LINK_FAILURES = {OFFLINE, TEMP_OFFLINE, FAILED}

# pyLoad refuses these before it runs the call.
_NOT_RUN = {401, 403, 404, 405, 413, 429}

pyload_store = JobStore(
    "pyload_downloads", "pyload-cleanup", ("url", "done_dir", "import_root")
)
forget_receipt = pyload_store.forget_receipt
owns = pyload_store.owns
removing = pyload_store.removing
holds_server = pyload_store.holds_server
jobs = pyload_store.jobs
drop_removals = pyload_store.drop_removals
# Records of the last successful read, for the native API during an outage.
_last_known = {}
_observed = Observations()


def has_jobs(shared_state):
    return bool(pyload_store.jobs(shared_state))


def _unknown():
    return Submission(
        "unknown", LogMessage("pyLoad submission is pending confirmation.")
    )


def _existing(job):
    if job["state"].startswith("removing_"):
        return Submission.removal_pending()
    return Submission("accepted") if job["state"] == "attached" else _unknown()


def archive_name(name):
    return _ARCHIVE.search(name) is not None


def _marker(job):
    """Tags a staged package, and every package pyLoad creates from its folder links.

    pyLoad copies the password into those, and nothing else that identifies them.
    """
    return f"[quasarr-{job['nonce']}]"


def _staging_name(job):
    """Finds a new package again before it carries the marker."""
    return f"{job['target_dir']}-staging"


class PyloadBackend:
    def __init__(self, shared_state, config):
        self.shared_state = shared_state
        self.config = config
        self.http = PyloadHTTP(config, shared_state.values.get("user_agent"))
        self.instance = (
            self.http.url,
            *(normalize_root(config.get(key)) for key in ("done_dir", "import_root")),
        )

    def health(self):
        return self.http.validate(self.config)

    def _current_health(self):
        # The worker keeps this current. A full check costs nine requests.
        known = self.shared_state.values.get("pyload_health")
        if isinstance(known, dict) and known.get("ready"):
            return known
        return self.health()

    def _known_offline(self):
        """Whether the worker could not reach pyLoad. Costs no request."""
        known = self.shared_state.values.get("pyload_health")
        return (
            isinstance(known, dict)
            and bool(known.get("configured"))
            and known.get("reachable") is False
        )

    def _folder_unchanged(self):
        """Whether pyLoad's script would still find the files of its jobs."""
        return normalize_root(self.http.storage_folder()) == self.instance[1]

    def _owns_instance(self, job):
        return self.instance == tuple(job[name] for name in pyload_store.instance)

    def _job(self, package_id, include_removed=False):
        if not package_id:
            return None
        rows = pyload_store.jobs(self.shared_state, package_id, include_removed)
        return rows[0] if rows else None

    def _refresh(self, job, include_removed=False):
        """The same job as stored now, or None if it is gone or was replaced."""
        current = self._job(job["package_id"], include_removed)
        return current if current and current["nonce"] == job["nonce"] else None

    def _change(self, job, state, native_id=None, delete_files=False):
        return pyload_store.transition(
            self.shared_state, job, state, native_id, delete_files
        )

    # --- submission -----------------------------------------------------------

    def submit(self, request):
        try:
            result = (
                self._submit(request)
                if pyload_store.dbfile(self.shared_state)
                else None
            )
        except sqlite3.Error:
            result = None
        if result is None:
            result = Submission(
                "unavailable", LogMessage("pyLoad job storage is unavailable.")
            )
        if result.status == "accepted":
            info(translate("pyLoad accepted <y>{title}</y>", title=request.title))
        elif result.status == "unknown":
            info(
                translate(
                    "pyLoad has not confirmed <y>{title}</y> yet. Quasarr keeps checking.",
                    title=request.title,
                )
            )
        else:
            warn(
                translate(
                    "pyLoad did not take <y>{title}</y>: {reason}",
                    title=request.title,
                    reason=result.reason.localized,
                )
            )
        return result

    def _submit(self, request):
        from quasarr.downloads.backends import existing_submission

        job = self._job(request.package_id)
        if job is not None:
            return _existing(job)
        urls = valid_urls(request.urls)
        if not urls:
            return Submission(
                "rejected",
                LogMessage("The release contains no valid download links."),
            )
        health = self._current_health()
        # Settings and claims share this lock. Recheck after network reads so
        # switching instances or submitting in another worker cannot race us.
        with pyload_store.selection_lock:
            job = self._job(request.package_id)
            if job is not None:
                return _existing(job)
            # A parallel grab may have used another downloader before a switch.
            existing = existing_submission(
                self.shared_state, request.package_id, skip="pyload"
            )
            if existing is not None:
                return existing
            if self.shared_state.values.get("configfile"):
                from quasarr.downloads.backends.config import (
                    pyload_config,
                    selected_backend,
                )

                if (
                    selected_backend(self.shared_state) != "pyload"
                    or pyload_config(self.shared_state) != self.config
                ):
                    return Submission(
                        "unavailable",
                        LogMessage("pyLoad configuration changed. Try again."),
                    )
            if not health["ready"]:
                return Submission("unavailable", health["reason"])
            claim = pyload_store.claim(
                self.shared_state,
                request.package_id,
                request.title,
                self.instance,
                new_job_folder("Quasarr-", request.title),
            )
            if claim is None:
                return _unknown()
        return self._stage(claim, urls, request)

    def _stage(self, job, urls, request):
        """Create an empty package, claim it, then hand over the links.

        A busy pyLoad opens folder links even in the collector, so the marker has
        to be in place first. Without links nothing can download, so a failure
        before that point never leaves work behind.
        """
        native_id = self._create_package(job, wait=True)
        if native_id is None:
            return self._not_staged(job)
        if not self._change(job, "claimed", native_id):
            return self._withdraw(job, native_id)
        current = self._refresh(job)
        if not _still_claimed(current, native_id):
            return self._withdraw(job, native_id)
        job = current
        # pyLoad has a single password for hoster links and archives.
        password = request.archive_password or request.download_password or ""
        marked = self.http.send(
            "setPackageData",
            wait=True,
            package_id=native_id,
            data={
                "_folder": job["target_dir"],
                "name": job["title"],
                "password": _marker(job) + password,
            },
        )
        # Each call can wait for the rate limit, and a removal can come in meanwhile.
        if not _still_claimed(self._refresh(job), native_id):
            return self._withdraw(job, native_id)
        if marked is None or marked.status_code != 200:
            self.http.send("deletePackages", wait=True, package_ids=[native_id])
            return self._not_staged(job)
        added = self.http.send("addFiles", wait=True, package_id=native_id, links=urls)
        if added is not None and added.status_code in _NOT_RUN:
            if not _still_claimed(self._refresh(job), native_id):
                return self._withdraw(job, native_id)
            self.http.send("deletePackages", wait=True, package_ids=[native_id])
            return self._not_staged(job)
        # The links may be in pyLoad now. From here on the job is never sent again.
        if not self._change(job, "attached") or added is None:
            return _unknown()
        return Submission("accepted") if added.status_code == 200 else _unknown()

    def _create_package(self, job, wait=False):
        """Add an empty package and return its ID, even if the answer was lost."""
        name = _staging_name(job)
        response = self.http.send("addPackage", wait=wait, name=name, links=[], dest=0)
        if response is not None:
            package_id = _result(response)
            return package_id if type(package_id) is int else None
        try:
            packages = self.http.packages()
        except PyloadReadError:
            return None
        return next((row["pid"] for row in packages if row["name"] == name), None)

    def _withdraw(self, job, native_id):
        """Finish a removal that came in before pyLoad got the links."""
        # Nothing was downloaded, so there are no files to decide about.
        deleted = self.http.send("deletePackages", wait=True, package_ids=[native_id])
        if deleted is not None and deleted.status_code == 200:
            current = self._refresh(job)
            if current is not None and current["state"] == "removing_package":
                self._change(current, "removed")
        # Otherwise polling removes the package. The grab is over either way.
        return _unknown()

    def _not_staged(self, job):
        pyload_store.release(self.shared_state, job, staged=True)
        return Submission(
            "unavailable", LogMessage("pyLoad did not create the package.")
        )

    # --- progress -------------------------------------------------------------

    def snapshot(self, advance=True):
        jobs = pyload_store.jobs(self.shared_state)
        rows = JobRows(jobs, _last_known, LogMessage("pyLoad unavailable"), _log_state)
        _observed.keep(jobs)
        if not jobs:
            return Snapshot(rows.queue, rows.history, not self._known_offline())
        try:
            state = self.http.state()
        except PyloadReadError:
            state = None
        if state is not None and state["storage_folder"] != self.instance[1]:
            # Import paths and file cleanup only fit the folder the jobs started in.
            state = None
        for job in jobs:
            if job["state"].startswith("removing_"):
                if not (advance and state and self._resume_removal(job, state)):
                    rows.wait(job, LogMessage("Removal pending"))
            elif job["finished_size"] is not None:
                # Verified once. Clearing finished packages in pyLoad is fine.
                rows.completed(job)
                if advance and state and self._owns_instance(job):
                    self._drop_spare(job, state["packages"])
            elif state is None or not self._owns_instance(job):
                _restart_waits(job)
                rows.unavailable(job)
            else:
                try:
                    self._snapshot_job(job, state, advance, rows)
                except PyloadReadError:
                    _restart_waits(job)
                    rows.unavailable(job)
        if state is not None:
            rows.remember()
        return Snapshot(
            rows.queue, rows.history, state is not None, records=rows.records
        )

    def _snapshot_job(self, job, state, advance, rows):
        owned = _owned_packages(job, state["packages"])
        if not owned or not any(package["links"] for package in owned):
            if job["state"] == "claimed":
                waiting = _may_be_submitting(job)
            else:
                missing = _observed.unchanged_for(
                    job, "missing", True, state["read_at"]
                )
                waiting = missing < MISSING_TIMEOUT
            if waiting:
                rows.wait(job, LogMessage("Awaiting pyLoad confirmation"))
            else:
                rows.finish(
                    job,
                    failure=LogMessage("The package is no longer in pyLoad."),
                    stage="link_collection",
                )
            return
        _observed.unchanged_for(job, "missing", False)
        running = [package for package in owned if not package["collector"]]
        if not running:
            self._collect(job, owned, state, advance, rows)
        elif len(running) > 1:
            raise PyloadReadError(200)
        else:
            # Whatever is still in the collector are the mirrors not tried yet.
            spare = [package for package in owned if package["collector"]]
            self._progress(job, running[0], spare, state, advance, rows)

    def _collect(self, job, owned, state, advance, rows):
        """Start one complete mirror once pyLoad has checked the links."""
        if state["paused"]:
            _observed.unchanged_for(job, "links", None)
            rows.wait(job, LogMessage("Paused"), "paused", "link_collection")
            return
        if len(owned) > 1 or owned[0]["pid"] != job["native_id"]:
            if advance:
                self._advance(self._merge, job)
            rows.wait(job, LogMessage("Checking links"))
            return
        mirrors = self._mirrors(job, owned[0])
        if mirrors is not None and not mirrors:
            failure = (
                LogMessage("pyLoad cannot take folder links from Quasarr.")
                if all(_is_folder(link) for link in owned[0]["links"])
                else LogMessage("No hoster has all files of this release.")
            )
            rows.finish(job, failure=failure, stage="link_collection")
            return
        if mirrors and advance:
            self._advance(self._start, job)
        rows.wait(job, LogMessage("Checking links"))

    @staticmethod
    def _advance(step, *args):
        try:
            step(*args)
        except PyloadReadError as exc:
            # Too many requests is not an outage. The next poll repeats the step.
            if exc.status != 429:
                raise

    @staticmethod
    def _mirrors(job, package):
        """Every complete mirror, best first, or None while links are checked."""
        # Opening a folder replaces links, and the new ones need a check of their own.
        urls = frozenset(link["url"] for link in package["links"])
        timed_out = _observed.unchanged_for(job, "links", urls) >= LINK_CHECK_TIMEOUT
        if not links_resolved(
            [_as_download(link) for link in package["links"]], timed_out
        ):
            return None
        # Links no plugin knows go last. pyLoad opens folder links only in the
        # queue, where the new packages start in folders Quasarr does not know.
        links = [
            _as_download(link)
            for link in sorted(
                package["links"], key=lambda link: link["plugin"] == "DefaultPlugin"
            )
            if not _is_folder(link)
        ]
        mirrors = []
        while chosen := choose_mirror(links):
            mirrors.append(chosen)
            used = {_host(link) for link in links if link["id"] in chosen}
            links = [link for link in links if _host(link) not in used]
        return mirrors

    def _merge(self, job):
        """Bring all staged links into the one package Quasarr follows.

        They are spread out after pyLoad opened a folder, after an interrupted
        start, and once a mirror failed and only the other ones are left.
        """
        with pyload_store.cleanup_lock:
            job = self._refresh(job)
            if job is None or job["state"].startswith("removing_"):
                return
            owned = _owned_packages(job, self.http.packages())
            if not owned or not all(package["collector"] for package in owned):
                return
            # pyLoad drops the first package once its only folder link is opened.
            main = next((p for p in owned if p["pid"] == job["native_id"]), owned[0])
            if main["pid"] != job["native_id"]:
                # Files of a mirror that failed must not mix with the next one.
                if job["state"] == "attached":
                    folder = new_job_folder("Quasarr-", job["title"])
                    if not pyload_store.record(
                        self.shared_state, job, target_dir=folder
                    ):
                        return
                    job = self._refresh(job)
                    if job is None:
                        return
                if not self._change(job, job["state"], main["pid"]):
                    return
                self.http.send(
                    "setPackageData",
                    package_id=main["pid"],
                    data={"_folder": job["target_dir"], "name": job["title"]},
                )
            present = {link["url"] for link in main["links"]}
            for package in owned:
                if package["pid"] == main["pid"]:
                    continue
                links = [
                    link["url"]
                    for link in package["links"]
                    if link["url"] not in present
                ]
                if links:
                    added = self.http.send(
                        "addFiles", package_id=main["pid"], links=links
                    )
                    if added is None or added.status_code != 200:
                        return
                    present.update(links)
                self.http.send("deletePackages", package_ids=[package["pid"]])

    def _start(self, job):
        # Shared with removal: a poll must never start a package being deleted.
        with pyload_store.cleanup_lock:
            job = self._refresh(job)
            if job is None or job["state"].startswith("removing_"):
                return
            package = self._staged_package(job)
            mirrors = package and self._mirrors(job, package)
            if not mirrors:
                return
            chosen = mirrors[0]
            password = package["password"].removeprefix(_marker(job))
            urls = {link["fid"]: link["url"] for link in package["links"]}
            spare = [urls[fid] for mirror in mirrors[1:] for fid in sorted(mirror)]
            if spare and not self._keep_spare(job, password, spare):
                return
            unwanted = [fid for fid in urls if fid not in chosen]
            if unwanted:
                self.http.send("deleteFiles", file_ids=unwanted)
            self.http.send(
                "setPackageData",
                package_id=package["pid"],
                data={"_folder": job["target_dir"], "password": password},
            )
            package = self._staged_package(job)
            if (
                package is None
                or package["folder"] != job["target_dir"]
                or package["password"] != password
                or {link["fid"] for link in package["links"]} != chosen
            ):
                return
            if job["state"] == "claimed" and not self._change(job, "attached"):
                return
            started = self.http.send("pushToQueue", package_id=package["pid"])
            if started is None or started.status_code != 200:
                return
            info(
                translate(
                    "Starting <y>{title}</y> in pyLoad with {count} links",
                    title=job["title"],
                    count=len(chosen),
                )
            )

    def _keep_spare(self, job, password, urls):
        """Park the other mirrors in the collector, where nothing downloads."""
        pid = self._create_package(job)
        if pid is None:
            return False
        for function, body in (
            (
                "setPackageData",
                {"data": {"name": job["title"], "password": _marker(job) + password}},
            ),
            ("addFiles", {"links": urls}),
        ):
            response = self.http.send(function, package_id=pid, **body)
            if response is None or response.status_code != 200:
                self.http.send("deletePackages", package_ids=[pid])
                return False
        return True

    def _next_mirror(self, job, failed_pid):
        """Drop the failed mirror. The next poll starts one that is left."""
        with pyload_store.cleanup_lock:
            job = self._refresh(job)
            if job is None or job["state"].startswith("removing_"):
                return
            owned = _owned_packages(job, self.http.packages())
            running = [package for package in owned if not package["collector"]]
            if not running or len(running) == len(owned) or _extracting(running):
                return
            # The poll may be outdated: another one may have started the next
            # mirror since, or the failed links may have been restarted.
            if [package["pid"] for package in running] != [failed_pid] or not any(
                link["status"] in _LINK_FAILURES for link in running[0]["links"]
            ):
                return
            if not self._folder_unchanged():
                return
            # Parts of a failed mirror are of no use, so their files can go too.
            if not self._delete(job, running, delete_files=True):
                return
            info(
                translate(
                    "A mirror of <y>{title}</y> failed in pyLoad. Trying the next one.",
                    title=job["title"],
                )
            )

    def _drop_spare(self, job, packages):
        """Delete the mirrors a finished job did not need. Polling repeats this."""
        try:
            if not _spare_packages(job, packages):
                return
            with pyload_store.cleanup_lock:
                job = self._refresh(job)
                if (
                    job is None
                    or job["state"] != "attached"
                    or job["finished_size"] is None
                ):
                    return
                # The poll may be outdated, so only what is still spare can go.
                spare = _spare_packages(job, self.http.packages())
                if spare:
                    self._delete(job, spare, delete_files=False)
        except PyloadReadError:
            # The download is complete either way.
            return

    def _staged_package(self, job):
        package = self.http.package(job["native_id"])
        if package is None or not package["collector"]:
            return None
        return package if _owned_packages(job, [package]) else None

    def _progress(self, job, package, spare, state, advance, rows):
        links = package["links"]
        statuses = {link["status"] for link in links}
        names = [link["name"] for link in links]
        archive = any(archive_name(name) for name in names)
        sizes = [link["size"] for link in links]
        total = sum(sizes) if all(sizes) else None
        loaded = sum(
            link["size"]
            if link["status"] in (FINISHED, SKIPPED, PROCESSING)
            else max(0, link["size"] - state["left"][link["fid"]])
            if link["status"] == DOWNLOADING and link["fid"] in state["left"]
            else 0
            for link in links
        )
        if spare and statuses & _LINK_FAILURES:
            if advance:
                self._advance(self._next_mirror, job, package["pid"])
            rows.wait(job, LogMessage("Checking links"))
            return
        if statuses & {OFFLINE, TEMP_OFFLINE}:
            failure = LogMessage("A required pyLoad link is offline.")
            rows.finish(job, loaded, archive, failure, total=total)
            return
        if FAILED in statuses:
            # pyLoad's own error text can contain links and paths.
            failure = LogMessage("A required pyLoad download failed.")
            rows.finish(job, loaded, archive, failure, total=total)
            return
        if not statuses <= {FINISHED, SKIPPED}:
            _observed.unchanged_for(job, "extracting", None)
        else:
            if archive and not self._extraction_done(job, state):
                label = LogMessage("Extracting")
                rows.wait(
                    job, label, "extracting", "extraction", total, loaded, archive
                )
                return
            if advance:
                pyload_store.record(
                    self.shared_state,
                    job,
                    finished_size=loaded,
                    finished_archive=archive,
                )
                if spare:
                    self._drop_spare(job, state["packages"])
            rows.finish(job, loaded, archive)
            return
        if archive and statuses <= {FINISHED, SKIPPED, PROCESSING}:
            label, phase, stage = (
                LogMessage("Extracting"),
                "extracting",
                "extraction",
            )
        elif statuses & {DOWNLOADING, PROCESSING}:
            label, phase, stage = (
                LogMessage("Downloading"),
                "downloading",
                "downloading",
            )
        elif ABORTED in statuses or state["paused"]:
            label, phase, stage = LogMessage("Paused"), "paused", "downloading"
        else:
            label, phase, stage = LogMessage("Queued"), "queued", "downloading"
        eta = None
        if phase == "downloading":
            speed = sum(state["speed"].get(link["fid"], 0) for link in links)
            eta = time_left(loaded, total, speed)
        rows.wait(job, label, phase, stage, total, loaded, archive, eta)

    @staticmethod
    def _extraction_done(job, state):
        """All links are loaded, and pyLoad has had nothing to extract for a while."""
        # It extracts one package at a time, so this one may be waiting.
        busy = _extracting(state["packages"])
        waited = _observed.unchanged_for(job, "extracting", busy, state["read_at"])
        return not busy and waited >= EXTRACTION_IDLE_TIME

    # --- removal --------------------------------------------------------------

    def remove(self, package_id, delete_files=True):
        try:
            # Read before waiting for the lock: only this job was meant.
            job = self._job(package_id, include_removed=True)
            with pyload_store.cleanup_lock:
                removed = job is not None and self._remove(
                    self._refresh(job, include_removed=True), delete_files
                )
        except (PyloadReadError, sqlite3.Error):
            removed = False
        if removed:
            info(
                translate(
                    "Removed package {package_id} from pyLoad", package_id=package_id
                )
            )
        else:
            warn(
                translate(
                    "Could not remove package {package_id} from pyLoad yet",
                    package_id=package_id,
                )
            )
        return removed

    def retry_removal(self, job):
        """Retry a pending removal, but leave a newer job of the release alone."""
        return self._resume_removal(job)

    def _resume_removal(self, job, state=None):
        """Finish a removal that pyLoad was too busy for, or could not be asked for."""
        try:
            if state is not None:
                owned = _owned_packages(job, state["packages"])
                if _extracting(owned) or _links_may_follow(job, owned):
                    return False
            with pyload_store.cleanup_lock:
                # A finished removal may have made room for a new job by now.
                removed = self._remove(self._refresh(job, include_removed=True), False)
        except (PyloadReadError, sqlite3.Error):
            return False
        if removed:
            info(
                translate(
                    "Removed package {package_id} from pyLoad",
                    package_id=job["package_id"],
                )
            )
        return removed

    def _remove(self, job, delete_files):
        if job is None:
            return False
        if job["state"] == "removed":
            return True
        packages = None
        if self._owns_instance(job):
            try:
                packages = self.http.packages()
                if not self._folder_unchanged():
                    packages = None
            except PyloadReadError:
                packages = None
        owned = _owned_packages(job, packages or [])
        while job["state"] != "removing_package" or (
            delete_files and not job["delete_files"]
        ):
            # The grab changes the job too. Repeat, so that no removal gets lost.
            self._change(job, "removing_package", delete_files=delete_files)
            job = self._refresh(job, include_removed=True)
            if job is None:
                return False
            if job["state"] == "removed":
                return True
        if packages is None:
            # The next poll that reaches pyLoad finishes this.
            return False
        if _links_may_follow(job, owned):
            # pyLoad must not get links for a package that is gone. Polling
            # removes it once they arrived, or once the grab must be over.
            return False
        if owned:
            # pyLoad cannot interrupt an extraction, and deleting the package
            # would block its whole API until that is done.
            if _extracting(owned):
                return False
            if not self._delete(job, owned, job["delete_files"]):
                return False
        elif job["delete_files"] and job["native_id"] is not None:
            # Already cleared in pyLoad, maybe with partial files left. Its script
            # still needs a package that names the folder.
            package_id = self._create_package(job)
            if package_id is None or not self._delete(
                job, [{"pid": package_id, "collector": True}], delete_files=True
            ):
                return False
        return self._change(job, "removed")

    def _delete(self, job, packages, delete_files):
        # One marked package is enough. It can be in the collector: the user can move
        # a started one there, and one made only for the script never leaves it.
        marker = _marker(job) + DELETE_FILES
        running = [package for package in packages if not package["collector"]]
        targets = running or packages[:1]
        if not delete_files:
            # An earlier mirror cleanup may have marked a package before
            # pyLoad refused to delete it. Honor a subsequent keep-files request.
            targets = [p for p in packages if p["password"] == marker]
        for package in targets:
            marked = self.http.send(
                "setPackageData",
                package_id=package["pid"],
                data={
                    "_folder": job["target_dir"],
                    "password": marker if delete_files else _marker(job),
                },
            )
            if marked is None or marked.status_code != 200:
                return False
        deleted = self.http.send(
            "deletePackages", package_ids=[package["pid"] for package in packages]
        )
        return deleted is not None and deleted.status_code == 200


def _result(response):
    if response is None or response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _owned_packages(job, packages):
    """Packages of this job. Another package in its folder blocks every action."""
    marker = _marker(job)
    owned = [
        package
        for package in packages
        if package["password"].startswith(marker)
        or package["name"] == _staging_name(job)
        or (
            package["pid"] == job["native_id"]
            and package["folder"] == job["target_dir"]
        )
    ]
    if any(
        package not in owned
        and package["folder"].casefold() == job["target_dir"].casefold()
        for package in packages
    ):
        raise PyloadReadError(200)
    return owned


def _spare_packages(job, packages):
    """Mirrors parked in the collector, never the package that was downloaded."""
    return [
        package
        for package in _owned_packages(job, packages)
        if package["collector"] and package["pid"] != job["native_id"]
    ]


def _restart_waits(job):
    """Time without a valid read never counts as missing or idle."""
    _observed.unchanged_for(job, "missing", None)
    _observed.unchanged_for(job, "extracting", None)


def _may_be_submitting(job):
    return time.time() - job["submitted_at"] < CLAIM_TIMEOUT


def _still_claimed(job, native_id):
    return (
        job is not None and job["state"] == "claimed" and job["native_id"] == native_id
    )


def _links_may_follow(job, owned):
    """Whether a grab may still create the package or hand over its links."""
    return (
        job["finished_size"] is None
        and not any(package["links"] for package in owned)
        and _may_be_submitting(job)
    )


def _extracting(packages):
    return any(
        link["status"] == PROCESSING
        for package in packages
        for link in package["links"]
    )


def _is_folder(link):
    # pyLoad's API does not tell folder plugins apart, but it names them alike.
    return link["plugin"].endswith("Folder")


def _host(link):
    return (urlsplit(link["url"]).hostname or "").removeprefix("www.")


def _as_download(link):
    """A pyLoad link in the shape the shared mirror choice works on."""
    status = link["status"]
    name = link["name"]
    # An unchecked link is named after its URL, with the slashes removed.
    if re.sub(r"\W", "", name) == re.sub(r"\W", "", link["url"]):
        path = urlsplit(link["url"]).path.rstrip("/")
        name = unquote(path.rsplit("/", 1)[-1]) or name
    for suffix in (".html", ".htm"):
        name = name.removesuffix(suffix)
    return {
        "id": link["fid"],
        "url": link["url"],
        "name": name,
        "status": "crawling" if status == DECRYPTING else "collected",
        "online": "online"
        if status == ONLINE
        else "offline"
        if status in (OFFLINE, TEMP_OFFLINE, FAILED, ABORTED)
        else None,
    }


def _log_state(record, failure):
    title, state = record["details"]["name"], record["state"]
    if state == "downloading":
        info(translate("pyLoad is downloading <y>{title}</y>", title=title))
    elif state == "extracting":
        info(translate("pyLoad is extracting <y>{title}</y>", title=title))
    elif state == "paused":
        info(translate("pyLoad paused <y>{title}</y>", title=title))
    elif state == "completed":
        info(translate("pyLoad finished <y>{title}</y>", title=title))
    elif failure:
        warn(
            translate(
                "pyLoad could not download <y>{title}</y>: {reason}",
                title=title,
                reason=failure.localized,
            )
        )
