"""Queue, history and native API rows of the jobs a downloader owns."""

import threading

from quasarr.downloads.backends.locations import map_path
from quasarr.downloads.packages.jd_status import format_eta
from quasarr.downloads.packages.presentation import history_slot, queue_slot
from quasarr.storage.categories import (
    download_categories_reader,
    get_download_category_from_package_id,
)

_last_known_lock = threading.Lock()


class JobRows:
    """Each job once as a SABnzbd slot and once as a record for the native API."""

    def __init__(self, jobs, last_known, unavailable_label, log_state):
        self.queue, self.history, self.records = [], [], []
        self.failures = {}
        # Records of the last successful read, for the native API during an outage.
        # A retry reuses the public ID but must never inherit an old import path.
        self._nonces = {job["package_id"]: job["nonce"] for job in jobs}
        self._last_known = last_known
        self._unavailable_label = unavailable_label
        self._log_state = log_state
        self._read_categories = download_categories_reader()

    def _category(self, job):
        return get_download_category_from_package_id(
            job["package_id"], self._read_categories
        )

    def wait(
        self,
        job,
        label,
        state="queued",
        stage="link_collection",
        total=None,
        loaded=0,
        archive=False,
        eta=None,
    ):
        # Known once the download runs, as with JDownloader.
        folder = None if stage == "link_collection" else _folder(job)
        self.queue.append(
            _queue(job, self._category(job), label, total, loaded, archive, eta, folder)
        )
        self.records.append(
            _record(job, state, stage, total, loaded, archive, folder=folder, eta=eta)
        )

    def finish(
        self,
        job,
        loaded=0,
        archive=False,
        failure="",
        stage="downloading",
        total=None,
    ):
        """A failed job keeps its real total, or None while that is unknown."""
        row = _history(job, self._category(job), loaded, archive, failure)
        self.history.append(row)
        if failure:
            self.failures[job["package_id"]] = failure
        self.records.append(
            _record(
                job,
                "failed" if failure else "completed",
                stage if failure else "done",
                total if failure else loaded,
                loaded,
                archive,
                failure,
                None if failure else row["storage"],
            )
        )

    def completed(self, job):
        """A job whose completion is recorded. Its server may have cleared it."""
        self.finish(job, job["finished_size"], bool(job["finished_archive"]))

    def unavailable(self, job, label=None):
        with _last_known_lock:
            known = self._last_known.get(job["nonce"])
        if known and known["state"] == "failed":
            # A failure is final. Back in the queue, it would look like a retry.
            self.history.append(
                _history(
                    job,
                    self._category(job),
                    known["details"]["bytesLoaded"],
                    known["is_archive"],
                    known["error"],
                )
            )
        else:
            self.queue.append(
                _queue(job, self._category(job), label or self._unavailable_label)
            )
        self.records.append(known or _record(job, "queued", "link_collection"))

    def remember(self):
        with _last_known_lock:
            for record in self.records:
                known = self._last_known.get(self._nonces[record["comment"]])
                if (known or {}).get("state") != record["state"]:
                    self._log_state(record, self.failures.get(record["comment"]))
            self._last_known.clear()
            self._last_known.update(
                {self._nonces[row["comment"]]: row for row in self.records}
            )


def _record(
    job,
    state,
    stage,
    total=None,
    loaded=0,
    archive=False,
    failure="",
    folder=None,
    eta=None,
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
            "eta": eta,
        },
        "is_archive": archive,
        "extraction_ok": archive and state == "completed",
        "state": state,
        "stage": stage,
    }


def _folder(job):
    return map_path(job["done_dir"], job["target_dir"])


def _queue(
    job, category, label, total=None, loaded=0, archive=False, eta=None, folder=None
):
    return queue_slot(
        package_id=job["package_id"],
        title=job["title"],
        phase=label,
        category=category,
        total=total,
        loaded=loaded,
        archive=archive,
        eta=None if eta is None else format_eta(eta),
        storage=folder or "/",
    )


def _history(job, category, loaded, archive, failure=""):
    return history_slot(
        package_id=job["package_id"],
        title=job["title"],
        category=category,
        size=loaded,
        storage="/" if failure else _folder(job),
        failure=failure,
        archive=archive,
        extraction=("FAILED" if failure else "SUCCESSFUL") if archive else "",
    )
