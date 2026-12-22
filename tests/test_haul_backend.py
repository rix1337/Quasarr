import sqlite3
import tempfile
import threading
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
    owns,
    validate_config,
)
from quasarr.downloads.backends.haul_http import HaulReadError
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
                self.settings = deepcopy(kwargs["json"])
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


if __name__ == "__main__":
    unittest.main()
