import random
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.haul import (
    HaulBackend,
    _starter,
    has_jobs,
    haul_store,
    owns,
    validate_config,
)
from quasarr.downloads.backends.haul_http import HaulReadError
from quasarr.downloads.backends.haul_packages import (
    PackageIndex,
    archive_name,
    owned_package,
)
from quasarr.downloads.backends.locations import (
    is_release_folder,
    normalize_root,
    release_folder,
)
from quasarr.downloads.packages.jd_status import format_eta
from quasarr.providers import shared_state as runtime_state
from quasarr.storage.lock import ProcessLocalFileLock

_CONFIG = {
    "url": "http://haul.invalid:7331",
    "token": "synthetic-token",
    "done_dir": "/completed",
}
_SETTINGS = {
    "version": "0.1.27",
    "doneDir": "/completed",
    "extractors": ["7zz"],
}
_ID = "Quasarr_test"
_TITLE = "Example Release"
_LINK = "https://files.invalid/Example.txt"


class _Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self.body = deepcopy(body)

    def json(self):
        return self.body


class _Haul:
    def __init__(self):
        self.settings = deepcopy(_SETTINGS)
        self.start_works = True
        self.packages = []
        self.collector = []
        self.calls = []
        self.link_outcome = 200
        self.link_delete_works = True
        self.package_readable = True
        self.files_readable = True
        self.file_delete_works = True
        self.folder = False
        self.extracting = None
        self.contents = []
        self.next_id = 1

    def request(self, method, url, **kwargs):
        path = url.split("/api/", 1)[1]
        self.calls.append((method, path, kwargs))
        if path == "settings":
            return _Response(200, self.settings)
        if path == "packages":
            if not self.package_readable:
                return _Response(503)
            collector = kwargs.get("params", {}).get("view") == "collector"
            rows = self.collector if collector else self.packages
            return _Response(200, [self.view(row, collector) for row in rows])
        if path == "links":
            if self.link_outcome in {401, 403, 422}:
                return _Response(self.link_outcome)
            payload = kwargs["json"]
            native_id = self.next_id
            self.next_id += 1
            self.collector.append(
                {
                    "id": native_id,
                    "targetDir": payload["targetDir"],
                    "source": payload["source"],
                    "category": payload["category"],
                    "externalId": payload["externalId"],
                    "extract": None,
                    "downloads": [],
                }
            )
            if self.link_outcome == "timeout":
                raise requests.Timeout("synthetic-token")
            if self.link_outcome == "read-fails":
                self.package_readable = False
            return _Response(200, {"packageId": native_id})
        if path.startswith("downloads/") and method == "DELETE":
            for row in self.collector if self.link_delete_works else []:
                row["downloads"] = [
                    d for d in row["downloads"] if d["id"] != int(path.split("/")[1])
                ]
            return _Response(204)
        if path.startswith("packages/") and path.endswith("/start"):
            if not self.start_works:
                return _Response(500)
            self.start(int(path.split("/")[1]))
            return _Response(204)
        if path.startswith("packages/") and method == "DELETE":
            native_id = int(path.split("/")[1])
            for rows in (self.packages, self.collector):
                rows[:] = [row for row in rows if row["id"] != native_id]
            return _Response(204)
        if path == "files":
            if not self.files_readable:
                return _Response(503)
            relative = kwargs["params"]["path"]
            if relative == "":
                entries = [self.dir_entry("Quasarr")] if self.folder else []
            elif relative == "Quasarr":
                entries = (
                    [self.dir_entry(self.target, extracting=self.extracting)]
                    if self.folder
                    else []
                )
            elif relative == self.target and self.folder:
                entries = self.contents
            else:
                return _Response(400)
            return _Response(
                200,
                {
                    "path": relative,
                    "root": self.settings["doneDir"],
                    "entries": entries,
                    "extracting": self.extracting if relative == self.target else None,
                },
            )
        if path == "files/delete":
            if self.file_delete_works:
                self.folder = False
            return _Response(204 if self.file_delete_works else 409)
        raise AssertionError((method, path))

    def view(self, package, collector):
        """A package as Haul reports it, with one status for all of it."""
        downloads = package["downloads"]
        states = {download["status"] for download in downloads}
        if states & {"resolving", "downloading"}:
            status = "downloading"
        elif "crawling" in states:
            status = "crawling"
        elif collector:
            status = "collected"
        elif "queued" in states:
            status = "queued"
        elif package["extract"] in ("pending", "running"):
            status = "extracting"
        elif "paused" in states or not downloads:
            status = "paused"
        elif states & {"failed", "collected"} or package["extract"] == "failed":
            status = "failed"
        else:
            status = "finished"
        folder = f"{self.settings['doneDir']}/{package['targetDir']}"
        return {"status": status, "folder": folder, "eta": None, **package}

    @property
    def target(self):
        """The folder of the last submitted package."""
        posts = [kwargs["json"] for _, path, kwargs in self.calls if path == "links"]
        return posts[-1]["targetDir"] if posts else "Quasarr/none"

    def start(self, native_id):
        for row in [row for row in self.collector if row["id"] == native_id]:
            self.collector.remove(row)
            self.packages.append(row)
            for download in row["downloads"]:
                if download["status"] == "collected":
                    download["status"] = "queued"

    @staticmethod
    def dir_entry(path, extracting=None):
        return {
            "name": path.rsplit("/", 1)[-1],
            "path": path,
            "dir": True,
            "extracting": extracting,
        }

    def download(
        self, name="Example.txt", status="finished", extract=None, size=12, loaded=12
    ):
        if self.collector and not self.packages:
            self.start(self.collector[0]["id"])
        package = self.packages[0]
        package["extract"] = extract
        package["downloads"] = [
            {
                "packageId": package["id"],
                "name": name,
                "status": status,
                "bytesDone": loaded,
                "size": size,
            }
        ]
        self.folder = True
        self.contents = [self.file_entry(name, loaded)]

    def file_entry(self, name, size):
        return {
            "name": name,
            "path": f"{self.target}/{name}",
            "dir": False,
            "size": size,
        }


def _outcome(find, *args):
    try:
        return find(*args)
    except HaulReadError:
        return HaulReadError


def _compare_every_package(job, packages):
    """The plain rule that decides which files may be deleted."""

    def within(path, folder):
        path, folder = path.casefold(), folder.casefold()
        return path == folder or path.startswith(folder + "/")

    matches = [
        package
        for package in packages
        if package["targetDir"] == job["target_dir"]
        and package["source"] == "quasarr"
        and package.get("externalId") in (None, job["package_id"])
        and (job["native_id"] is None or package["id"] == job["native_id"])
    ]
    folder = normalize_root(f"{job['done_dir']}/{job['target_dir']}")
    conflicts = [
        package
        for package in packages
        if package not in matches
        and (
            package["id"] == job["native_id"]
            or within(normalize_root(package["folder"]), folder)
        )
    ]
    if conflicts or len(matches) > 1:
        raise HaulReadError()
    return matches[0] if matches else None


class TestHaulBackend(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state = SimpleNamespace(
            values={
                "dbfile": str(Path(self.directory, "quasarr.db")),
                "user_agent": "Quasarr-test",
            }
        )
        self.enterContext(patch.dict(runtime_state.values, self.state.values))
        # The real lock file is shared by every Quasarr and test run on this machine.
        cleanup_lock = ProcessLocalFileLock(str(Path(self.directory, "cleanup.lock")))
        self.enterContext(patch.object(haul_store, "cleanup_lock", cleanup_lock))
        self.server = _Haul()
        self.enterContext(
            patch(
                "quasarr.downloads.backends.haul_http.requests.request",
                self.server.request,
            )
        )
        self.backend = self.restart()
        self.request = DownloadRequest(
            _ID, _TITLE, (_LINK, _LINK), "synthetic-download", "synthetic-archive"
        )

        self.addCleanup(self.wait_for_starts)

    def restart(self):
        return HaulBackend(self.state, dict(_CONFIG))

    def wait_for_starts(self):
        deadline = time.monotonic() + 10
        while _starter._jobs:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def poll(self):
        """One poll and the starts it causes."""
        snapshot = self.restart().snapshot()
        self.wait_for_starts()
        return snapshot

    def requests(self, *wanted):
        return [call[:2] for call in self.server.calls if call[0] in wanted]

    def test_submit_deduplicates_and_keeps_secrets_out_of_db(self):
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        self.assertEqual(self.restart().submit(self.request).status, "accepted")
        self.assertTrue(has_jobs(self.state))
        posts = [
            kwargs
            for method, path, kwargs in self.server.calls
            if (method, path) == ("POST", "links")
        ]
        self.assertEqual(len(posts), 1)
        self.assertEqual(
            posts[0]["json"],
            {
                "links": _LINK,
                "packageName": _TITLE,
                "targetDir": "Quasarr/Example Release",
                "start": False,
                "source": "quasarr",
                "category": None,
                "externalId": _ID,
                "downloadPassword": "synthetic-download",
                "passwords": "synthetic-archive",
                "autoExtract": True,
                "deleteArchives": True,
                "removeArchiveDownloads": False,
                "askArchivePassword": False,
            },
        )
        self.assertEqual(posts[0]["headers"]["Authorization"], "Bearer synthetic-token")
        self.assertEqual(posts[0]["headers"]["User-Agent"], "Quasarr-test")
        self.assertFalse(posts[0]["allow_redirects"])
        db = Path(self.state.values["dbfile"]).read_bytes()
        for value in (
            "synthetic-download",
            "synthetic-archive",
            _LINK,
            "synthetic-token",
        ):
            self.assertNotIn(value.encode(), db)

    def test_simultaneous_submit_only_posts_once(self):
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait(timeout=3)
            return self.restart().submit(self.request)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            self.assertTrue(all(future.result(timeout=5) for future in futures))
        self.assertEqual(len(self.server.collector), 1)

    def test_timeout_recovers_only_a_unique_exact_owner_and_read_only_stays_pending(
        self,
    ):
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        self.server.download()
        extra = dict(self.server.packages[0], id=99)
        self.server.packages.append(extra)
        self.assertFalse(self.restart().snapshot().history)
        self.assertFalse(self.restart().remove(_ID))
        self.server.packages.remove(extra)
        self.assertFalse(self.restart().snapshot(advance=False).history)
        self.assertEqual(self.restart().snapshot().history[0]["status"], "Completed")

    def test_positive_response_id_stays_pinned_when_followup_poll_fails(self):
        self.server.link_outcome = "read-fails"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        self.server.package_readable = True
        self.server.download()
        self.server.packages[0]["id"] = 99
        self.assertFalse(self.restart().snapshot().history)
        self.assertFalse(self.restart().remove(_ID))
        self.server.packages[0]["id"] = 1
        self.server.download()
        self.assertEqual(self.restart().snapshot().history[0]["status"], "Completed")

    def test_delayed_response_cannot_pin_the_id_of_a_later_claim(self):
        def delay_old_response(method, url, **kwargs):
            result = self.server.request(method, url, **kwargs)
            if (
                method == "POST"
                and url.endswith("/links")
                and self.server.link_outcome == 200
            ):
                self.assertEqual(len(self.restart().snapshot().queue), 1)
                self.assertTrue(self.restart().remove(_ID))
                self.server.link_outcome = "timeout"
                self.assertEqual(self.restart().submit(self.request).status, "unknown")
            return result

        with patch(
            "quasarr.downloads.backends.haul_http.requests.request", delay_old_response
        ):
            self.assertEqual(self.backend.submit(self.request).status, "unknown")
        self.server.download()
        self.assertEqual(self.restart().snapshot().history[0]["status"], "Completed")

    def test_failure_after_intent_keeps_ownership_and_definite_rejection_releases_it(
        self,
    ):
        self.server.link_outcome = 422
        self.assertEqual(self.backend.submit(self.request).status, "rejected")
        self.assertFalse(owns(self.state, _ID, include_removed=True))
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        self.server.collector.clear()
        self.assertFalse(self.restart().remove(_ID))
        self.assertTrue(owns(self.state, _ID))

    def test_submission_that_never_arrived_fails_and_can_be_grabbed_again(self):
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        self.server.collector.clear()
        (row,) = self.backend.snapshot().queue
        self.assertIn("Awaiting Haul confirmation", row["phase"])
        with patch("quasarr.downloads.backends.haul.CLAIM_TIMEOUT", 0):
            (row,) = self.backend.snapshot().history
            self.assertEqual(row["status"], "Failed")
            self.assertTrue(self.backend.remove(_ID))
        self.assertFalse(has_jobs(self.state))
        self.server.link_outcome = 200
        self.assertEqual(self.backend.submit(self.request).status, "accepted")

    def test_finished_job_survives_clearing_haul_and_an_outage(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Completed")
        self.server.packages.clear()
        with patch("quasarr.downloads.backends.haul.MISSING_TIMEOUT", 0):
            (row,) = self.restart().snapshot().history
        self.assertEqual((row["status"], row["bytes"]), ("Completed", 12))
        self.server.settings["extractors"] = []
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Completed")
        self.assertTrue(self.backend.remove(_ID))

    def test_job_deleted_in_haul_fails_after_a_while(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(status="downloading", loaded=3)
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        self.server.packages.clear()
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        with patch("quasarr.downloads.backends.haul.MISSING_TIMEOUT", 0):
            (row,) = self.backend.snapshot().history
        self.assertIn("no longer in Haul", str(row["fail_message"]))
        self.assertTrue(self.backend.remove(_ID))

    def test_late_arrival_is_still_adopted(self):
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        late, self.server.collector = self.server.collector, []
        with patch("quasarr.downloads.backends.haul.CLAIM_TIMEOUT", 0):
            self.assertEqual(len(self.backend.snapshot().history), 1)
            self.server.collector = late
            self.assertEqual(len(self.backend.snapshot().queue), 1)

    def test_polling_finishes_a_removal_that_haul_could_not_do_yet(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="running")
        self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        self.server.packages[0]["extract"] = "done"
        self.assertEqual(len(self.backend.snapshot(advance=False).queue), 1)
        snapshot = self.backend.snapshot()
        self.assertEqual(snapshot.queue + snapshot.history, [])
        self.assertFalse(self.server.packages or self.server.folder)

    def test_removal_during_an_outage_is_kept_and_finished_later(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        with patch(
            "quasarr.downloads.backends.haul_http.requests.request",
            side_effect=requests.ConnectionError,
        ):
            self.assertFalse(self.backend.remove(_ID, delete_files=False))
            self.assertEqual(len(self.backend.snapshot().queue), 1)
        self.assertEqual(self.backend.snapshot().queue, [])
        self.assertFalse(self.server.packages)
        # The choice to keep the files outlives the outage.
        self.assertTrue(self.server.folder)

    def test_extractor_and_token_are_required(self):
        self.server.settings["extractors"] = []
        settings = validate_config(_CONFIG)
        self.assertTrue(settings["configured"])
        self.assertTrue(settings["reachable"])
        self.assertFalse(settings["ready"])
        self.assertNotIn("synthetic-token", str(settings))
        with patch(
            "quasarr.downloads.backends.haul_http.requests.request",
            return_value=_Response(401),
        ):
            self.assertFalse(validate_config(_CONFIG)["ready"])

    def test_archive_waits_for_extraction_across_restart(self):
        self.assertTrue(self.backend.submit(self.request))
        for extract in ("pending", "running"):
            self.server.download(name="Example.7z.001", extract=extract)
            self.assertFalse(self.restart().snapshot().history)
        self.server.download(name="Example.7z.001", extract="done")
        completed = self.restart().snapshot().history[0]
        self.assertEqual(completed["storage"], f"/completed/{self.server.target}")
        self.assertEqual(completed["nzo_id"], _ID)
        self.assertTrue(completed["extraction_ok"])

    def test_wrong_password_and_failed_link_do_not_expose_native_detail(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="failed")
        self.server.packages[0]["extractError"] = (
            "server_extract_wrongPassword: 'synthetic-archive'"
        )
        row = self.restart().snapshot().history[0]
        self.assertEqual(row["status"], "Failed")
        self.assertIn("password", row["fail_message"])
        self.assertNotIn("synthetic-archive", row["fail_message"])
        self.server.download(status="failed")
        self.assertEqual(self.restart().snapshot().history[0]["status"], "Failed")

    def test_malformed_polling_and_changed_root_never_allow_import_or_delete(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        self.server.packages[0]["status"] = "new"
        snapshot = self.backend.snapshot()
        self.assertFalse(snapshot.available)
        self.assertEqual(len(snapshot.queue), 1)
        self.assertFalse(self.backend.remove(_ID))
        self.server.download()
        self.server.settings["doneDir"] = "/changed"
        self.assertFalse(self.backend.snapshot().available)
        self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(len(self.server.packages), 1)

    def test_preclaim_storage_failure_is_unavailable(self):
        with patch(
            "quasarr.downloads.backends.haul.haul_store.claim",
            side_effect=sqlite3.OperationalError,
        ):
            self.assertEqual(self.backend.submit(self.request).status, "unavailable")
        self.assertEqual(self.server.packages, [])

    def test_cleanup_retries_files_after_restart_and_keeps_receipt(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        unrelated = {
            "id": 99,
            "targetDir": "Unrelated",
            "source": "manual",
            "extract": None,
            "downloads": [],
        }
        self.server.packages.append(unrelated)
        self.server.file_delete_works = False
        self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(self.server.packages, [unrelated])
        self.assertEqual(len(self.restart().snapshot().queue), 1)
        self.server.file_delete_works = True
        self.assertTrue(self.restart().remove(_ID, delete_files=False))
        self.assertFalse(self.server.folder)
        self.assertTrue(self.restart().remove(_ID))
        self.assertFalse(owns(self.state, _ID))
        self.assertTrue(owns(self.state, _ID, include_removed=True))
        deletes = [
            (path, kwargs.get("json"))
            for method, path, kwargs in self.server.calls
            if method != "GET"
        ]
        self.assertEqual(deletes.count(("packages/1", None)), 1)
        self.assertEqual(
            deletes.count(("files/delete", {"paths": [self.server.target]})), 3
        )

    def test_cleanup_checks_root_and_extraction_in_progress_after_settings_change(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="running")
        self.server.settings["extractors"] = []
        self.assertFalse(self.backend.health()["ready"])
        self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(len(self.server.packages), 1)
        self.server.packages[0]["extract"] = "failed"
        self.server.settings["doneDir"] = "/changed"
        self.assertFalse(self.restart().remove(_ID))
        self.assertEqual(len(self.server.packages), 1)
        self.server.settings["doneDir"] = _SETTINGS["doneDir"]
        self.assertTrue(self.restart().remove(_ID))
        self.assertFalse(self.server.packages)
        self.assertFalse(self.server.folder)

    def test_cleanup_can_resume_without_files_when_parent_listing_proves_absence(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.files_readable = False
        self.assertFalse(self.backend.remove(_ID))
        self.assertFalse(
            any(path == "files/delete" for _, path, _ in self.server.calls)
        )
        self.server.files_readable = True
        self.assertTrue(self.restart().remove(_ID))

    def test_cleanup_refuses_competing_collector_package_and_corrupt_target(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        self.server.collector.append(
            {
                "id": 99,
                "targetDir": self.server.target,
                "source": "manual",
                "extract": None,
                "downloads": [],
            }
        )
        self.assertFalse(self.backend.remove(_ID))
        self.server.collector.clear()
        with sqlite3.connect(self.state.values["dbfile"]) as database:
            database.execute("UPDATE haul_downloads SET target_dir = 'Other'")
        self.assertFalse(self.restart().remove(_ID))
        self.assertEqual(len(self.server.packages), 1)
        self.assertFalse(any(method == "DELETE" for method, _, _ in self.server.calls))

    def collect(self, *links):
        """Links as the Linksammler shows them: (url, name, online[, extra])."""
        self.server.collector[0]["downloads"] = [
            {
                "id": index,
                "packageId": self.server.collector[0]["id"],
                "url": url,
                "name": name,
                "online": online,
                "status": "collected",
                "bytesDone": 0,
                "size": 12,
                "error": None,
                **(extra[0] if extra else {}),
            }
            for index, (url, name, online, *extra) in enumerate(links, 1)
        ]

    def test_opaque_links_of_two_mirrors_start_one_complete_hoster(self):
        self.assertTrue(self.backend.submit(self.request))
        self.assertEqual(self.server.packages, [])
        self.collect(
            ("https://one.invalid/a1", "Example.part1.rar", "online"),
            ("https://one.invalid/a2", "a2", "offline"),
            ("https://two.invalid/b1", "Example.part1.rar", "online"),
            ("https://two.invalid/b2", "Example.part2.rar", "online"),
            ("https://two.invalid/b3", "Example.part2.rar", "online"),
        )
        self.assertFalse(self.backend.snapshot(advance=False).history)
        self.assertEqual(len(self.server.collector[0]["downloads"]), 5)
        self.assertEqual(self.poll().queue[0]["nzo_id"], _ID)
        self.assertEqual(self.server.collector, [])
        package = self.server.packages[0]
        self.assertEqual(package["id"], 1)
        self.assertEqual([d["id"] for d in package["downloads"]], [3, 4])

    def test_files_grouped_with_their_mirrors_start_the_complete_hoster(self):
        self.assertTrue(self.backend.submit(self.request))
        mirror = {"id": 9, "url": "https://two.invalid/b1", "online": "online"}
        self.collect(
            (
                "https://one.invalid/a1",
                "Example.part1.rar",
                "online",
                {"mirrors": [mirror]},
            ),
            ("https://two.invalid/b2", "Example.part2.rar", "online"),
        )
        self.assertFalse(self.poll().history)
        self.assertEqual(
            [d["id"] for d in self.server.packages[0]["downloads"]], [1, 2]
        )

    def test_start_waits_for_link_checks_and_survives_a_failed_cleanup(self):
        self.assertTrue(self.backend.submit(self.request))
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        pending = (_LINK, "Example.txt", "unknown")
        crawling = ("https://b.invalid/f", "f", "unknown", {"status": "crawling"})
        for links in ((pending,), (crawling,)):
            self.collect(*links)
            self.poll()
            self.assertEqual(len(self.server.collector), 1)
        with patch("quasarr.downloads.backends.haul.time.time", return_value=2**40):
            self.poll()
            self.assertEqual(len(self.server.collector), 1)
        self.collect(
            (_LINK, "Example.txt", "online"),
            ("https://b.invalid/f", "Example.txt", "online"),
        )
        self.server.link_delete_works = False
        self.poll()
        self.assertEqual(len(self.server.collector), 1)
        self.server.link_delete_works = True
        self.poll()
        self.assertEqual(len(self.server.packages[0]["downloads"]), 1)

    def test_failed_read_while_starting_lists_the_job_once(self):
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "online"))
        with patch.object(self.backend, "_start", side_effect=HaulReadError):
            self.assertEqual(len(self.backend.snapshot().queue), 1)

    def test_unchecked_link_starts_after_the_timeout(self):
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "unknown"))
        with patch("quasarr.downloads.backends.haul.time.time", return_value=2**40):
            self.poll()
        self.assertEqual(len(self.server.packages), 1)

    def test_release_without_a_complete_hoster_fails_and_can_be_removed(self):
        self.assertTrue(self.backend.submit(self.request))
        self.collect(
            ("https://one.invalid/a1", "a1", "offline"),
            ("https://two.invalid/b1", "Example.part1.rar", "online"),
            ("https://two.invalid/b3", "Example.part3.rar", "online"),
        )
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Failed")
        self.assertEqual(self.server.packages, [])
        self.assertTrue(self.backend.remove(_ID))
        self.assertEqual(self.server.collector, [])

    def test_options_travel_with_the_package_and_leave_haul_settings_alone(self):
        own = {
            "autoExtract": False,
            "deleteArchives": False,
            "removeArchiveDownloads": True,
            "askArchivePassword": True,
        }
        self.server.settings.update(own)
        self.assertTrue(validate_config(_CONFIG, configure=True)["ready"])
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        self.assertNotIn("PUT", [method for method, *_ in self.server.calls])
        payload = next(
            call["json"] for _, path, call in self.server.calls if path == "links"
        )
        self.assertEqual(
            {name: payload[name] for name in own},
            {name: not value for name, value in own.items()},
        )

    def test_older_versions_ask_for_an_update(self):
        for version, ready in (
            ("0.1.26", False),
            ("0.1.27", True),
            ("0.2.0", True),
            ("", False),
            (None, False),
        ):
            with self.subTest(version):
                self.server.settings["version"] = version
                health = validate_config(_CONFIG)
                self.assertEqual(health["ready"], ready)
                self.assertEqual("Update Haul" in str(health["reason"]), not ready)

    def test_a_missing_extractor_blocks_new_jobs_but_not_running_ones(self):
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        self.server.download()
        self.server.settings["extractors"] = []
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Completed")
        other = DownloadRequest("Quasarr_other", _TITLE, (_LINK,))
        self.assertEqual(self.backend.submit(other).status, "unavailable")

    def test_removal_before_arrival_is_remembered(self):
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        late, self.server.collector = self.server.collector, []
        self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(self.backend.submit(self.request).status, "rejected")
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        self.server.collector = late
        self.assertEqual(self.backend.snapshot().queue, [])
        self.assertEqual(self.server.collector, [])
        self.assertFalse(has_jobs(self.state))

    def test_link_check_time_starts_after_folder_expansion(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.collector[0]["createdAt"] = 5_000
        self.collect((_LINK, "opaque", "unknown", {"createdAt": 305_000}))
        now = time.time()
        for elapsed, started in ((130, 0), (410, 0), (430, 1)):
            with patch(
                "quasarr.downloads.backends.haul.time.time", return_value=now + elapsed
            ):
                self.poll()
            self.assertEqual(len(self.server.packages), started)

    def test_refused_start_is_not_logged_and_repeats(self):
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "online"))
        self.server.start_works = False
        with patch("quasarr.downloads.backends.haul.info") as logged:
            self.poll()
        logged.assert_not_called()
        self.server.start_works = True
        self.poll()
        self.assertEqual(len(self.server.packages), 1)

    def test_link_left_behind_by_the_start_fails_the_release(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        downloads = self.server.packages[0]["downloads"]
        downloads.append(dict(downloads[0], status="collected", online="offline"))
        (row,) = self.backend.snapshot().history
        self.assertIn("offline", str(row["fail_message"]))

    def snapshot_at(self, now, advance=True):
        with patch("time.monotonic", return_value=now):
            return self.backend.snapshot(advance)

    def test_archive_that_haul_finished_without_extracting_fails(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar")
        (row,) = self.backend.snapshot().history
        self.assertIn("did not extract", str(row["fail_message"]))

    def test_failed_file_waits_until_haul_gives_up_on_the_package(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(status="failed", loaded=3)
        failed = self.server.packages[0]["downloads"][0]
        for status, state in (
            ("downloading", "downloading"),
            ("queued", "queued"),
            ("paused", "paused"),
            ("finished", "failed"),
        ):
            with self.subTest(status):
                self.server.packages[0]["downloads"] = [
                    failed,
                    dict(failed, name="Other.txt", status=status),
                ]
                self.assertEqual(self.backend.snapshot().records[0]["state"], state)

    def test_outages_never_count_as_a_missing_package(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(status="downloading", loaded=3)
        self.snapshot_at(100)
        self.server.packages.clear()
        self.assertEqual(len(self.snapshot_at(110).queue), 1)
        with patch.object(self.server, "package_readable", False):
            self.assertFalse(self.snapshot_at(120).available)
        self.assertEqual(len(self.snapshot_at(500).queue), 1)
        self.assertEqual(len(self.snapshot_at(559).queue), 1)
        self.assertEqual(len(self.snapshot_at(560).history), 1)

    def test_without_jobs_the_last_health_check_decides_availability(self):
        offline = {"configured": True, "reachable": False, "ready": False}
        for health, available in (
            (None, True),
            (offline, False),
            (dict(offline, reachable=True), True),
            (dict(offline, configured=False), True),
        ):
            with self.subTest(health):
                self.state.values["haul_health"] = health
                self.assertIs(self.backend.snapshot().available, available)
        self.assertEqual(self.server.calls, [])

    def test_malformed_downloads_are_unavailable_until_readable_again(self):
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "online"))
        with patch.dict(self.server.collector[0]["downloads"][0], url=None):
            snapshot = self.backend.snapshot()
            self.assertFalse(snapshot.available)
            self.assertEqual(len(snapshot.queue), 1)
        self.assertEqual(self.server.packages, [])
        self.server.download(status="downloading", loaded=3)
        self.assertTrue(self.backend.snapshot().available)
        for change in ({"status": "new"}, {"bytesDone": None}, {"packageId": 99}):
            with (
                self.subTest(change),
                patch.dict(self.server.packages[0]["downloads"][0], change),
            ):
                snapshot = self.backend.snapshot()
                self.assertFalse(snapshot.available)
                self.assertEqual(len(snapshot.queue), 1)
                self.assertEqual(snapshot.records[0]["state"], "downloading")
        self.assertTrue(self.backend.snapshot().available)

    def test_package_without_downloads_yet_keeps_waiting(self):
        self.assertTrue(self.backend.submit(self.request))
        self.assertTrue(self.backend.snapshot().available)
        self.server.download()
        self.server.packages[0]["downloads"] = []
        snapshot = self.backend.snapshot()
        self.assertTrue(snapshot.available)
        self.assertEqual(len(snapshot.queue), 1)

    def test_failed_download_keeps_its_full_size(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(status="failed", loaded=3)
        details = self.backend.snapshot().records[0]["details"]
        self.assertEqual((details["bytesLoaded"], details["bytesTotal"]), (3, 12))

    def test_only_archives_haul_extracts_count_as_archives(self):
        for name in ("a.rar", "a.r00", "a.part1.rar", "a.zip", "a.7z", "a.7z.001"):
            self.assertTrue(archive_name(name), name)
        for name in ("a.tar", "a.tar.gz", "a.tgz", "a.gz", "a.bz2", "a.xz"):
            self.assertFalse(archive_name(name), name)

    def test_message_keys_decide_the_extraction_error(self):
        self.assertTrue(self.backend.submit(self.request))
        name = "The.Password.rar"
        for key, expected in (
            ("server_extract_wrongPassword", "password"),
            ("server_extract_partsMissing", "volumes"),
            ("server_extract_notDownloaded", "volumes"),
            ("server_extract_noSpace", "failed."),
        ):
            self.server.download(name=name, extract="failed")
            self.server.packages[0]["extractError"] = f'\x02["{key}",{{"a":"{name}"}}]'
            (row,) = self.backend.snapshot().history
            self.assertIn(expected, str(row["fail_message"]))

    def test_manual_package_in_a_parent_folder_does_not_block_jobs(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        manual = [
            dict(self.server.packages[0], id=number, targetDir=folder, source="manual")
            for number, folder in ((98, ""), (99, "Quasarr"))
        ]
        self.server.packages += manual
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Completed")
        self.assertTrue(self.backend.remove(_ID))
        self.assertEqual(self.server.packages, manual)
        nested = dict(manual[0], targetDir=f"{self.server.target}/Extras")
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        nested["targetDir"] = f"{self.server.target}/Extras"
        self.server.packages.append(nested)
        self.assertFalse(self.backend.remove(_ID))

    def test_time_left_reported_by_haul_is_known_at_once(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(status="downloading", size=1000, loaded=100)
        for reported in (42, 0, None):
            with self.subTest(reported):
                self.server.packages[0]["eta"] = reported
                snapshot = self.restart().snapshot()
                self.assertEqual(snapshot.records[0]["details"]["eta"], reported)
                self.assertEqual(snapshot.queue[0]["timeleft"], format_eta(reported))

    def test_release_can_be_grabbed_again_after_keeping_its_files(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        self.assertEqual(self.server.target, "Quasarr/Example Release")
        self.assertTrue(self.backend.remove(_ID, delete_files=False))
        self.assertTrue(self.server.folder)
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        self.assertEqual(self.server.target, "Quasarr/Example Release-2")

    def submit_as(self, package_id):
        request = replace(self.request, package_id=package_id)
        self.assertEqual(self.backend.submit(request).status, "accepted")
        return self.server.target

    def test_category_and_package_id_reach_haul(self):
        package_id = f"Quasarr_movies_{'a' * 32}"
        self.submit_as(package_id)
        (package,) = self.server.collector
        self.assertEqual(package["category"], "movies")
        self.assertEqual(package["externalId"], package_id)

    def test_folder_is_the_title_until_something_else_uses_it(self):
        self.assertEqual(self.submit_as(_ID), "Quasarr/Example Release")
        # Known from the store alone, as Haul may not list the package yet.
        self.server.collector.clear()
        self.assertEqual(self.submit_as("Quasarr_b"), "Quasarr/Example Release-2")
        self.assertTrue(self.backend.remove("Quasarr_b"))
        self.assertEqual(self.submit_as("Quasarr_c"), "Quasarr/Example Release-2")

    def test_folder_of_a_package_added_by_hand_is_not_shared(self):
        self.server.collector.append(
            {
                "id": 99,
                "targetDir": "Quasarr/example release/Extras",
                "source": "manual",
                "extract": None,
                "downloads": [],
            }
        )
        self.assertEqual(self.submit_as(_ID), "Quasarr/Example Release-2")

    def test_unreadable_folders_submit_nothing(self):
        self.server.files_readable = False
        self.assertEqual(self.backend.submit(self.request).status, "unavailable")
        self.assertFalse(has_jobs(self.state))
        self.assertFalse(self.server.collector)

    def test_folder_of_an_unconfirmed_removed_job_stays_reserved(self):
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        late = self.server.collector[:]
        self.server.collector.clear()
        with patch("quasarr.downloads.backends.haul.CLAIM_TIMEOUT", 0):
            self.assertTrue(self.backend.remove(_ID))
        self.server.link_outcome = 200
        self.assertEqual(self.submit_as(_ID), "Quasarr/Example Release-2")
        self.server.collector += late
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        self.assertTrue(self.backend.remove(_ID))
        self.assertEqual(self.server.collector, late)

    def test_package_with_another_external_id_is_not_ours(self):
        self.submit_as(_ID)
        self.server.download()
        self.server.packages[0]["externalId"] = "Quasarr_other"
        self.assertFalse(self.backend.snapshot().history)
        self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(len(self.server.packages), 1)

    def test_job_from_before_the_update_is_kept_and_removed(self):
        self.submit_as(_ID)
        folder = f"Quasarr/Example-Release--{'a' * 32}"
        self.server.calls[-1:] = [
            ("POST", "links", {"json": {"targetDir": folder}}),
        ]
        with sqlite3.connect(self.state.values["dbfile"]) as database:
            database.execute("UPDATE haul_downloads SET target_dir = ?", (folder,))
        package = self.server.collector[0]
        package["targetDir"] = folder
        del package["externalId"], package["category"]
        self.server.download()
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Completed")
        self.assertTrue(self.backend.remove(_ID))
        self.assertFalse(self.server.packages or self.server.folder)

    def test_folder_names_stay_directly_in_quasarr(self):
        for title, name in (
            ("Example.Release.2026-GROUP", "Example.Release.2026-GROUP"),
            ("../../Example: Release", "Example- Release"),
            ("...", "release"),
            ("x" * 300, "x" * 200),
        ):
            with self.subTest(title):
                folder = release_folder(title, ())
                self.assertEqual(folder, f"Quasarr/{name}")
                self.assertTrue(is_release_folder(folder))
        for path in ("", "Quasarr", "Quasarr/", "Quasarr/..", "Quasarr/a/b", "Other/a"):
            with self.subTest(path):
                self.assertFalse(is_release_folder(path))

    def grab_again(self):
        """Replace the job by a later grab of the same release, already loaded."""
        haul_store.drop_jobs(self.state)
        self.server.packages.clear()
        self.server.collector.clear()
        self.assertEqual(self.restart().submit(self.request).status, "accepted")
        self.server.download()

    def assert_untouched(self, calls):
        (job,) = haul_store.jobs(self.state)
        self.assertEqual((job["state"], job["delete_files"]), ("attached", 0))
        self.assertEqual(len(self.server.packages), 1)
        self.assertTrue(self.server.folder)
        self.assertEqual(
            [call[:2] for call in self.server.calls[calls:] if call[0] != "GET"], []
        )

    def test_stale_poll_never_removes_a_later_grab(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="running")
        self.assertFalse(self.backend.remove(_ID))
        resume = self.backend._resume_removal
        calls = []

        def grabbed_first(stale, timeout):
            self.grab_again()
            calls.append(len(self.server.calls))
            return resume(stale, timeout)

        with patch.object(self.backend, "_resume_removal", grabbed_first):
            self.backend.snapshot()
        self.assert_untouched(*calls)

    def test_removal_that_waited_for_the_lock_never_removes_a_later_grab(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        read = threading.Event()
        find = self.backend._job

        def job(*args, **kwargs):
            result = find(*args, **kwargs)
            read.set()
            return result

        with (
            patch.object(self.backend, "_job", job),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            with haul_store.cleanup_lock:
                future = pool.submit(self.backend.remove, _ID)
                self.assertTrue(read.wait(timeout=5))
                self.assertTrue(self.restart().remove(_ID))
                self.grab_again()
                calls = len(self.server.calls)
            self.assertFalse(future.result(timeout=5))
        self.assert_untouched(calls)

    def check_replaced_after(self, step):
        self.server.link_outcome = 200
        self.assertTrue(self.backend.submit(self.request))
        self.server.collector.clear()
        change = self.backend._change
        claims = []

        def replace(job, state, *args):
            changed = change(job, state, *args)
            if state == step:
                haul_store.drop_jobs(self.state)
                self.server.link_outcome = "timeout"
                self.restart().submit(self.request)
                # Haul does not list the package of the new grab yet.
                self.server.collector.clear()
                claims.extend(haul_store.jobs(self.state))
            return changed

        with patch.object(self.backend, "_change", replace):
            self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(claims[0]["state"], "claimed")
        self.assertEqual(
            [tuple(job) for job in haul_store.jobs(self.state)],
            [tuple(job) for job in claims],
        )
        with patch("quasarr.downloads.backends.haul.CLAIM_TIMEOUT", 0):
            self.assertTrue(self.backend.remove(_ID))

    def test_job_replaced_during_a_removal_is_left_alone(self):
        for step in ("removing_package", "removing_files"):
            with self.subTest(step):
                self.check_replaced_after(step)

    def test_stale_poll_never_starts_a_later_grab(self):
        self.assertTrue(self.backend.submit(self.request))
        (stale,) = haul_store.jobs(self.state)
        self.assertTrue(self.backend.remove(_ID))
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "online"))
        self.backend._start(stale)
        self.assertEqual(self.server.packages, [])

    def staged(self, number, hosts=3, links=4):
        """A checked release that waits for its start. Only the first hoster stays."""
        package_id = f"Quasarr_test_{number}"
        request = replace(
            self.request, package_id=package_id, title=f"Example {number}"
        )
        self.assertTrue(self.backend.submit(request))
        package = self.server.collector[-1]
        package["downloads"] = [
            {
                "id": package["id"] * 1000 + host * 100 + link,
                "packageId": package["id"],
                "url": f"https://host{host}.invalid/{link}",
                "name": f"Example.part{link}.rar",
                "online": "online",
                "status": "collected",
                "bytesDone": 0,
                "size": 12,
            }
            for host in range(hosts)
            for link in range(1, links + 1)
        ]
        return package_id

    def hold(self, path):
        """Let Haul answer a request only once the test allows it."""
        asked, answer = threading.Event(), threading.Event()
        self.addCleanup(answer.set)
        request = self.server.request

        def held(method, url, **kwargs):
            if method != "GET" and url.endswith(path):
                asked.set()
                self.assertTrue(answer.wait(timeout=5), "Nothing else went on")
            return request(method, url, **kwargs)

        self.enterContext(
            patch("quasarr.downloads.backends.haul_http.requests.request", held)
        )
        return asked, answer

    def test_polls_do_not_wait_for_a_start_and_never_start_twice(self):
        self.staged(1)
        asked, answer = self.hold("/downloads/1101")
        for _ in range(3):
            (row,) = self.restart().snapshot().queue
            self.assertEqual(str(row["phase"]), "Checking links")
            self.assertTrue(asked.wait(timeout=5))
        self.assertEqual(self.requests("DELETE"), [])
        answer.set()
        self.wait_for_starts()
        self.assertEqual(len(self.requests("DELETE")), 8)
        self.assertEqual(self.requests("POST")[1:], [("POST", "packages/1/start")])
        self.assertEqual(str(self.poll().queue[0]["phase"]), "Queued")

    def test_two_workers_start_a_package_once(self):
        # Another process has a worker of its own. Only the lock is shared.
        self.staged(1)
        (job,) = haul_store.jobs(self.state)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for future in [pool.submit(self.restart()._start, job) for _ in range(2)]:
                future.result(timeout=5)
        self.assertEqual(len(self.requests("DELETE")), 8)
        self.assertEqual(self.requests("POST")[1:], [("POST", "packages/1/start")])

    def test_removal_during_a_start_wins_over_queued_starts(self):
        first, second = self.staged(1), self.staged(2)
        asked, answer = self.hold("/downloads/1101")
        self.backend.snapshot()
        self.assertTrue(asked.wait(timeout=5))
        # The pause between two starts lasts until the waiting removals are through.
        removed = threading.Event()
        pause = SimpleNamespace(time=time.time, sleep=lambda _: removed.wait(timeout=5))
        with (
            patch("quasarr.downloads.backends.haul.time", pause),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            removals = [pool.submit(self.restart().remove, i) for i in (first, second)]
            answer.set()
            self.assertTrue(all(removal.result(timeout=5) for removal in removals))
            removed.set()
        self.wait_for_starts()
        self.assertEqual(self.server.collector + self.server.packages, [])
        self.assertNotIn(("POST", "packages/2/start"), self.requests("POST"))

    def test_poll_with_a_pending_removal_does_not_wait_for_a_start(self):
        self.staged(1)
        removed = self.staged(2)
        self.server.package_readable = False
        self.assertFalse(self.backend.remove(removed))
        self.server.package_readable = True
        self.server.collector.reverse()
        asked, answer = self.hold("/downloads/1101")
        (starting,) = haul_store.jobs(self.state, "Quasarr_test_1")
        _starter.add(self.backend, starting)
        self.assertTrue(asked.wait(timeout=5))
        phases = [str(row["phase"]) for row in self.backend.snapshot().queue]
        self.assertEqual(phases, ["Checking links", "Removal pending"])
        answer.set()
        self.wait_for_starts()
        self.assertEqual(len(self.poll().queue), 1)
        self.assertFalse(haul_store.removing(self.state, removed))

    def test_failed_request_ends_a_start_and_the_next_poll_finishes_it(self):
        # The first part alone would look like a verified and complete mirror.
        self.staged(1, hosts=2)
        downloads = self.server.collector[0]["downloads"]
        downloads[1]["online"] = "offline"
        for download in downloads[4:]:
            download["online"] = "unknown"
        request = self.server.request
        for failure in (requests.Timeout(), _Response(500)):

            def fail(method, url, failure=failure, **kwargs):
                if not url.endswith("downloads/1001"):
                    return request(method, url, **kwargs)
                if isinstance(failure, Exception):
                    raise failure
                return failure

            with (
                patch("quasarr.downloads.backends.haul_http.requests.request", fail),
                patch("quasarr.downloads.backends.haul.LINK_CHECK_TIMEOUT", -1),
            ):
                self.poll()
            self.assertEqual(self.requests("DELETE"), [])
        with patch("quasarr.downloads.backends.haul.LINK_CHECK_TIMEOUT", -1):
            self.poll()
        kept = [download["id"] for download in self.server.packages[0]["downloads"]]
        self.assertEqual(kept, [1101, 1102, 1103, 1104])

    def test_failed_start_does_not_stop_the_others(self):
        self.staged(1)
        self.staged(2)
        start = HaulBackend._start

        def fail_first(backend, job):
            if job["package_id"] == "Quasarr_test_1":
                raise RuntimeError("synthetic")
            start(backend, job)

        with (
            patch.object(HaulBackend, "_start", fail_first),
            patch("quasarr.downloads.backends.haul.error") as logged,
        ):
            self.poll()
        logged.assert_called_once()
        self.assertEqual([package["id"] for package in self.server.packages], [2])
        self.poll()
        self.assertEqual(len(self.server.packages), 2)

    def poll_while_moving(self, **changes):
        """Start the first package after the Linksammler was read."""
        request = self.server.request

        def move(method, url, **kwargs):
            result = request(method, url, **kwargs)
            if kwargs.get("params", {}).get("view") == "collector":
                self.server.start(1)
                for package in self.server.packages:
                    package.update(changes)
            return result

        with patch("quasarr.downloads.backends.haul_http.requests.request", move):
            return self.backend.snapshot(advance=False)

    def test_package_that_starts_between_two_reads_stays_known(self):
        self.staged(1)
        self.staged(2)
        snapshot = self.poll_while_moving()
        self.assertTrue(snapshot.available)
        self.assertNotIn(
            "Haul unavailable", [str(row["phase"]) for row in snapshot.queue]
        )

    def test_two_packages_with_one_id_are_no_reliable_read(self):
        self.staged(1)
        snapshot = self.poll_while_moving(source="manual")
        self.assertFalse(snapshot.available)
        self.assertEqual(str(snapshot.queue[0]["phase"]), "Haul unavailable")

    def test_one_poll_prepares_each_folder_once(self):
        for number in range(1, 31):
            self.staged(number, hosts=1, links=1)
        with patch(
            "quasarr.downloads.backends.haul_packages.normalize_root",
            side_effect=normalize_root,
        ) as normalized:
            self.assertEqual(len(self.backend.snapshot(advance=False).queue), 30)
        # Checked, prepared and compared, each once per package.
        self.assertLessEqual(normalized.call_count, 3 * 30)

    def test_index_finds_the_same_owner_as_comparing_every_package(self):
        rng = random.Random(1)
        roots = ("/completed", "/Completed/", "/", "C:\\done", "C:/done", "done", "")
        names = ("a", "A", "a/b", "A/B/c", "ab", "Straße", "STRASSE", "a//b", "../a")
        names += ("İ", "i̇", "a/", "a b", "", " a ")
        seen = {"none": 0, "owner": 0, "error": 0}
        for _ in range(10_000):
            packages = [
                {
                    "id": rng.randint(1, 4),
                    "targetDir": rng.choice(names),
                    "source": rng.choice(("quasarr", "quasarr", "manual")),
                    "externalId": rng.choice((None, "one", "one", "two")),
                    "folder": f"{rng.choice(roots)}/{rng.choice(names)}",
                }
                for _ in range(rng.randint(0, 4))
            ]
            for package in packages:
                if rng.random() < 0.2:
                    del package["externalId"]
            packages += [dict(p) for p in packages if rng.random() < 0.05]
            index = PackageIndex(packages)
            for _ in range(3):
                job = {
                    "target_dir": rng.choice(names),
                    "done_dir": rng.choice(roots),
                    "package_id": rng.choice(("one", "two")),
                    "native_id": rng.choice((None, 1, 2, 3)),
                }
                expected = _outcome(_compare_every_package, job, packages)
                self.assertIs(_outcome(index.owned, job), expected, (job, packages))
                self.assertIs(_outcome(owned_package, job, packages), expected)
                kind = {None: "none", HaulReadError: "error"}
                seen["owner" if isinstance(expected, dict) else kind[expected]] += 1
        self.assertGreater(min(seen.values()), 300, seen)

    def check_racing_submission(self, steps, delete_files):
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        # Haul creates the package after the removal looked for it.
        late = self.server.collector[:]
        self.server.collector.clear()
        left = list(steps)
        change = self.backend._change

        def race(job, state, *args):
            if left:
                self.server.collector[:] = late
                (current,) = haul_store.jobs(self.state)
                self.assertTrue(change(current, left.pop(0), late[0]["id"]))
            return change(job, state, *args)

        with patch.object(self.backend, "_change", race):
            self.assertTrue(self.backend.remove(_ID, delete_files))
        self.assertEqual(left, [])
        self.assertEqual(self.server.collector, [])
        self.assertFalse(has_jobs(self.state))

    def test_removal_survives_every_step_of_a_racing_submission(self):
        self.server.link_outcome = "timeout"
        for steps in (("claimed",), ("claimed", "attached")):
            for delete_files in (True, False):
                with self.subTest(steps, delete_files=delete_files):
                    self.check_racing_submission(steps, delete_files)

    def test_removal_that_loses_to_a_submission_is_kept_during_an_outage(self):
        self.server.link_outcome = "timeout"
        self.assertEqual(self.backend.submit(self.request).status, "unknown")
        change = self.backend._change
        raced = []

        def race(job, state, *args):
            if not raced:
                raced.append(change(job, "attached", 1))
            return change(job, state, *args)

        self.server.package_readable = False
        with patch.object(self.backend, "_change", race):
            self.assertFalse(self.backend.remove(_ID))
        self.assertEqual(raced, [True])
        self.assertTrue(haul_store.removing(self.state, _ID))
        self.server.package_readable = True
        self.assertEqual(self.backend.snapshot().queue, [])
        self.assertFalse(self.server.collector or has_jobs(self.state))


if __name__ == "__main__":
    unittest.main()
