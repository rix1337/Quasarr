import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.haul import (
    HaulBackend,
    forget_receipt,
    has_jobs,
    haul_store,
    owns,
    validate_config,
)
from quasarr.downloads.backends.haul_http import HaulReadError
from quasarr.downloads.backends.haul_packages import archive_name
from quasarr.downloads.packages.jd_status import format_eta
from quasarr.providers import shared_state as runtime_state

_CONFIG = {
    "url": "http://haul.invalid:7331",
    "token": "synthetic-token",
    "done_dir": "/completed",
    "import_root": "/imports",
}
_SETTINGS = {
    "doneDir": "/completed",
    "autoExtract": True,
    "extractors": ["7zz"],
    "removeArchiveDownloads": False,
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
        self.settings_writable = True
        self.ignored_settings = ()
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
            if method == "PUT":
                if not self.settings_writable:
                    return _Response(400)
                self.settings = {
                    name: self.settings[name] if name in self.ignored_settings else new
                    for name, new in deepcopy(kwargs["json"]).items()
                }
            return _Response(200, self.settings)
        if path == "packages":
            if not self.package_readable:
                return _Response(503)
            collector = kwargs.get("params", {}).get("view") == "collector"
            return _Response(200, self.collector if collector else self.packages)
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
        if path.startswith("packages/") and path.endswith("/extract"):
            return _Response(202)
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

    @property
    def target(self):
        """The folder of the last submitted package."""
        posts = [kwargs["json"] for _, path, kwargs in self.calls if path == "links"]
        return posts[-1]["targetDir"] if posts else "Quasarr/none"

    def start(self, native_id):
        for row in [row for row in self.collector if row["id"] == native_id]:
            self.collector.remove(row)
            self.packages.append(row)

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

    def restart(self):
        return HaulBackend(self.state, dict(_CONFIG))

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
                "targetDir": self.server.target,
                "start": False,
                "source": "quasarr",
                "downloadPassword": "synthetic-download",
                "passwords": "synthetic-archive",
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
        self.assertIn("Awaiting Haul confirmation", row["filename"])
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
        self.server.settings["autoExtract"] = False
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

    def test_settings_auth_and_archive_retention_gate(self):
        self.server.settings["removeArchiveDownloads"] = True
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
        self.assertEqual(self.backend.submit(self.request).status, "unavailable")
        self.assertFalse(has_jobs(self.state))

    def test_archive_waits_for_extraction_and_payload_across_restart(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.7z.001")
        self.assertFalse(self.restart().snapshot().history)
        self.server.packages[0]["extract"] = "running"
        self.assertFalse(self.restart().snapshot().history)
        package = self.server.packages[0]
        package["extract"] = "done"
        self.assertFalse(self.restart().snapshot().history)
        package["downloads"].append(dict(package["downloads"][0], name="Readme.txt"))
        self.server.contents.append(self.server.file_entry("Readme.txt", 13))
        self.assertFalse(self.restart().snapshot().history)
        self.server.contents.append(self.server.file_entry("Movie.mkv", 10))
        completed = self.restart().snapshot().history[0]
        self.assertEqual(completed["storage"], f"/imports/{self.server.target}")
        self.assertEqual(completed["nzo_id"], _ID)
        self.assertTrue(completed["extraction_ok"])

    def test_wrong_password_and_failed_link_do_not_expose_native_detail(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="failed")
        self.server.packages[0]["extractError"] = "wrong password 'synthetic-archive'"
        row = self.restart().snapshot().history[0]
        self.assertEqual(row["status"], "Failed")
        self.assertIn("password", row["fail_message"])
        self.assertNotIn("synthetic-archive", row["fail_message"])
        self.server.download(status="failed")
        self.assertEqual(self.restart().snapshot().history[0]["status"], "Failed")

    def test_plain_output_requires_real_finished_download_and_file(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(loaded=0)
        self.assertFalse(self.restart().snapshot().history)
        self.server.download()
        self.server.contents = [self.server.file_entry("Unrelated.txt", 9)]
        self.assertFalse(self.restart().snapshot().history)
        self.server.contents = [self.server.file_entry("Example.txt", 13)]
        self.assertFalse(self.restart().snapshot().history)
        self.server.download(size=None)
        self.assertEqual(self.restart().snapshot().history[0]["status"], "Completed")

    def test_malformed_polling_and_changed_root_never_allow_import_or_delete(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(extract=[])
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
        forget_receipt(self.state, _ID)
        self.assertFalse(owns(self.state, _ID, include_removed=True))

    def test_cleanup_checks_root_and_extraction_in_progress_after_settings_change(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="running")
        self.server.settings["autoExtract"] = False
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
        self.assertEqual(self.backend.snapshot().queue[0]["nzo_id"], _ID)
        self.assertEqual(self.server.collector, [])
        package = self.server.packages[0]
        self.assertEqual(package["id"], 1)
        self.assertEqual([d["id"] for d in package["downloads"]], [3, 4])

    def test_start_waits_for_link_checks_and_survives_a_failed_cleanup(self):
        self.assertTrue(self.backend.submit(self.request))
        self.assertEqual(len(self.backend.snapshot().queue), 1)
        pending = (_LINK, "Example.txt", "unknown")
        crawling = ("https://b.invalid/f", "f", "unknown", {"status": "crawling"})
        for links in ((pending,), (crawling,)):
            self.collect(*links)
            self.backend.snapshot()
            self.assertEqual(len(self.server.collector), 1)
        with patch("quasarr.downloads.backends.haul.time.time", return_value=2**40):
            self.backend.snapshot()
            self.assertEqual(len(self.server.collector), 1)
        self.collect(
            (_LINK, "Example.txt", "online"),
            ("https://b.invalid/f", "Example.txt", "online"),
        )
        self.server.link_delete_works = False
        self.backend.snapshot()
        self.assertEqual(len(self.server.collector), 1)
        self.server.link_delete_works = True
        self.restart().snapshot()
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
            self.backend.snapshot()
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

    def test_haul_is_set_up_without_the_user(self):
        wanted = {
            "autoExtract": True,
            "deleteArchives": True,
            "removeArchiveDownloads": False,
            "askArchivePassword": False,
        }
        wrong = {name: not value for name, value in wanted.items()}
        self.server.settings.update(wrong, maxParallel=7)
        self.server.settings_writable = False
        self.assertFalse(validate_config(_CONFIG, configure=True)["ready"])
        self.server.settings_writable = True
        # A plain check never changes anything.
        self.assertFalse(validate_config(_CONFIG)["ready"])
        self.assertTrue(validate_config(_CONFIG, configure=True)["ready"])
        self.assertEqual(
            self.server.settings, {**_SETTINGS, **wanted, "maxParallel": 7}
        )
        self.server.calls.clear()
        self.assertTrue(validate_config(_CONFIG, configure=True)["ready"])
        self.assertEqual({method for method, *_ in self.server.calls}, {"GET"})

    def test_a_setting_haul_ignores_is_not_reported_as_applied(self):
        for name, wrong in (("deleteArchives", False), ("askArchivePassword", True)):
            with self.subTest(name):
                self.server.settings = {**_SETTINGS, name: wrong}
                self.server.ignored_settings = (name,)
                with patch(
                    "quasarr.downloads.backends.haul_http.log_setting"
                ) as logged:
                    health = validate_config(_CONFIG, configure=True)
                self.assertFalse(health["ready"])
                self.assertTrue(health["reason"])
                logged.assert_called_once_with(name, "Haul", not wrong, False)
                self.server.ignored_settings = ()
                self.assertTrue(validate_config(_CONFIG, configure=True)["ready"])

    def test_changed_options_block_new_jobs_but_not_running_ones(self):
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        self.server.download()
        self.server.settings.update(askArchivePassword=True, autoExtract=False)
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
                self.backend.snapshot()
            self.assertEqual(len(self.server.packages), started)

    def test_refused_start_is_not_logged_and_repeats(self):
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "online"))
        self.server.start_works = False
        with patch("quasarr.downloads.backends.haul.info") as logged:
            self.backend.snapshot()
        logged.assert_not_called()
        self.server.start_works = True
        self.backend.snapshot()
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

    def extractions(self):
        return sum(path.endswith("/extract") for _, path, _ in self.server.calls)

    def test_skipped_extraction_is_requested_once_and_then_fails(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar")
        for now, sent in ((100, 0), (150, 0), (170, 1), (200, 1)):
            self.assertEqual(len(self.snapshot_at(now).queue), 1)
            self.assertEqual(self.extractions(), sent)
        for advance in (True, False):
            (row,) = self.snapshot_at(240, advance).history
            self.assertIn("did not extract", str(row["fail_message"]))
        self.server.packages[0]["extract"] = "running"
        self.assertEqual(len(self.snapshot_at(250).queue), 1)
        # Haul lost it again. It is not asked a second time.
        self.server.packages[0]["extract"] = None
        self.assertEqual(len(self.snapshot_at(300).queue), 1)
        self.assertEqual(len(self.snapshot_at(311).history), 1)
        self.assertEqual(self.extractions(), 1)

    def test_plain_reads_never_fail_an_extraction_nobody_asked_for(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar")
        for now in (100, 200, 900):
            self.assertEqual(len(self.snapshot_at(now, advance=False).queue), 1)
        self.assertEqual(self.extractions(), 0)
        self.assertEqual(len(self.snapshot_at(901).queue), 1)
        self.assertEqual(self.extractions(), 1)

    def test_unanswered_extraction_request_is_repeated(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar")
        self.snapshot_at(100)
        send = self.backend.http.send
        for answer in (None, _Response(503)):
            with patch.object(
                self.backend.http,
                "send",
                side_effect=lambda method, path, answer=answer, **kwargs: (
                    answer if method == "POST" else send(method, path, **kwargs)
                ),
            ):
                self.assertEqual(len(self.snapshot_at(300).queue), 1)
        self.assertEqual(len(self.snapshot_at(400).queue), 1)
        self.assertEqual(self.extractions(), 1)

    def test_extraction_is_not_requested_for_a_changed_or_removed_package(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar")
        self.snapshot_at(100)
        (job,) = haul_store.jobs(self.state)
        package = self.server.packages[0]
        for change in (
            {"extract": "running"},
            {"downloads": [dict(package["downloads"][0], status="downloading")]},
            {"downloads": []},
        ):
            with self.subTest(change), patch.dict(package, change):
                self.backend._extract(job)
        self.server.packages.clear()
        self.backend._extract(job)
        self.server.packages.append(package)
        extract = self.backend._extract

        def removed_first(stale):
            self.assertTrue(self.backend.remove(_ID))
            self.server.packages.append(package)
            extract(stale)

        with patch.object(self.backend, "_extract", removed_first):
            self.snapshot_at(200)
        self.assertEqual(self.extractions(), 0)

    def test_extraction_request_waits_for_the_cleanup_lock(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar")
        (job,) = haul_store.jobs(self.state)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with haul_store.cleanup_lock:
                future = pool.submit(self.backend._extract, job)
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.2)
                self.assertTrue(self.backend.remove(_ID))
            future.result(timeout=5)
        self.assertEqual(self.extractions(), 0)

    def test_missing_or_truncated_output_fails_after_a_while(self):
        self.assertTrue(self.backend.submit(self.request))
        truncated = [self.server.file_entry("Example.txt", 5)]
        cases = (
            ("Example.txt", None, [], {}),
            ("Example.txt", None, truncated, {}),
            ("Example.txt", None, truncated, {"loaded": 5}),
            ("Example.rar", "done", [], {}),
        )
        for start, (name, extract, contents, sizes) in enumerate(cases, 1):
            with self.subTest(name=name, contents=contents, sizes=sizes):
                self.server.download(name=name, extract=extract, **sizes)
                self.server.contents = contents
                now = start * 1000
                self.assertEqual(len(self.snapshot_at(now).queue), 1)
                self.assertEqual(len(self.snapshot_at(now + 59).queue), 1)
                (row,) = self.snapshot_at(now + 60).history
                self.assertIn("missing or have the wrong size", row["fail_message"])
        self.server.folder = False
        self.assertEqual(len(self.snapshot_at(9000).history), 1)
        # Output that shows up after all still completes the job.
        self.server.download()
        self.assertEqual(self.snapshot_at(9001).history[0]["status"], "Completed")

    def test_growing_output_restarts_the_wait(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        for now, size in ((100, 3), (155, 6), (210, 9)):
            self.server.contents = [self.server.file_entry("Example.txt", size)]
            self.assertEqual(len(self.snapshot_at(now).queue), 1)
        self.assertEqual(len(self.snapshot_at(269).queue), 1)
        self.assertEqual(len(self.snapshot_at(270).history), 1)

    def test_outages_and_unknown_reads_never_count_as_missing_output(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        unknown = [dict(self.server.file_entry("Example.txt", 0), size=None)]
        for start, (name, value) in enumerate(
            (
                ("package_readable", False),
                ("files_readable", False),
                ("extracting", {"percent": 1}),
                ("contents", unknown),
            ),
            1,
        ):
            with self.subTest(name):
                now = start * 1000
                self.server.download(status="downloading")
                self.snapshot_at(now - 1)
                self.server.download()
                self.server.contents = []
                self.assertEqual(len(self.snapshot_at(now).queue), 1)
                with patch.object(self.server, name, value):
                    self.assertEqual(len(self.snapshot_at(now + 10).queue), 1)
                    self.assertEqual(len(self.snapshot_at(now + 500).queue), 1)
                self.assertEqual(len(self.snapshot_at(now + 501).queue), 1)
                self.assertEqual(len(self.snapshot_at(now + 561).history), 1)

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

    def test_nested_archive_counts_as_extracted(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download(name="Example.rar", extract="done")
        self.server.contents = [
            dict(self.server.file_entry("Inner.zip", 9), kind="archive")
        ]
        self.assertEqual(self.backend.snapshot().history[0]["status"], "Completed")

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

    def test_time_left_comes_from_size_and_speed(self):
        self.assertTrue(self.backend.submit(self.request))
        clock = SimpleNamespace(monotonic=lambda: self.now)
        with patch(
            "quasarr.downloads.backends.job_store.time.monotonic", clock.monotonic
        ):

            def left(now, loaded, status="downloading"):
                self.now = now
                self.server.download(status=status, size=1000, loaded=loaded)
                snapshot = self.restart().snapshot()
                self.assertEqual(
                    snapshot.queue[0]["timeleft"],
                    format_eta(snapshot.records[0]["details"]["eta"]),
                )
                return snapshot.records[0]["details"]["eta"]

            self.assertIsNone(left(100, 100))
            self.assertEqual(left(110, 200), 80)
            # Reads right after each other do not make the speed jump.
            self.assertEqual(left(111, 205), 80)
            self.assertEqual(left(120, 200 + 300), 25)
            # Resuming starts over, so the pause does not count as slow.
            self.assertIsNone(left(500, 500, "paused"))
            self.assertIsNone(left(600, 500))
            self.assertEqual(left(610, 600), 40)
            row = self.restart().snapshot().queue[0]
            self.assertEqual(row["storage"], f"/imports/{self.server.target}")

    def test_release_can_be_grabbed_again_after_keeping_its_files(self):
        self.assertTrue(self.backend.submit(self.request))
        self.server.download()
        first = self.server.target
        self.assertTrue(self.backend.remove(_ID, delete_files=False))
        self.assertTrue(self.server.folder)
        self.assertEqual(self.backend.submit(self.request).status, "accepted")
        self.assertRegex(self.server.target, r"^Quasarr/Example-Release--[0-9a-f]{32}$")
        self.assertNotEqual(first, self.server.target)

    def grab_again(self):
        """Replace the job by a later grab of the same release, already loaded."""
        haul_store.drop_removals(self.state)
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

        def grabbed_first(stale):
            self.grab_again()
            calls.append(len(self.server.calls))
            return resume(stale)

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
                haul_store.drop_removals(self.state)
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

    def test_stale_poll_never_starts_or_extracts_a_later_grab(self):
        self.assertTrue(self.backend.submit(self.request))
        (stale,) = haul_store.jobs(self.state)
        self.assertTrue(self.backend.remove(_ID))
        self.assertTrue(self.backend.submit(self.request))
        self.collect((_LINK, "Example.txt", "online"))
        self.backend._start(stale)
        self.assertEqual(self.server.packages, [])
        self.server.download(name="Example.rar")
        self.backend._extract(stale)
        self.assertEqual(self.extractions(), 0)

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
