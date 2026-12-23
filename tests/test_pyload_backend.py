"""pyLoad-ng as a downloader, against a server that behaves like the real one."""

import html
import re
import subprocess
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from quasarr.downloads.backends import lifecycle, pyload_http
from quasarr.downloads.backends import pyload as pyload_backend
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.job_store import Observations
from quasarr.downloads.backends.locations import new_job_folder
from quasarr.downloads.backends.pyload import (
    PyloadBackend,
    archive_name,
    has_jobs,
    holds_server,
    owns,
    validate_config,
)
from quasarr.providers import shared_state as runtime_state
from quasarr.web import help as help_page

_ID = "Quasarr_test"
_TITLE = "Example Release"
_KEY = "pl_synthetic-key"
_A = [f"https://one.invalid/Example.7z.00{n}" for n in (1, 2)]
_B = [f"https://two.invalid/Example.7z.00{n}" for n in (1, 2)]
_C = [f"https://three.invalid/Example.7z.00{n}" for n in (1, 2)]
_FOLDER = "https://one.invalid/folder/x"
_PLAIN = "https://files.invalid/Example.txt"
_EXTRACT = {
    "enabled": True,
    "waitall": False,
    "destination": "",
    "delete": True,
    "deltotrash": False,
}
FINISHED, OFFLINE, ONLINE, QUEUED, FAILED, PROCESSING = 0, 1, 2, 3, 8, 13
TEMP_OFFLINE = 6
_READS = {
    "getServerVersion",
    "statusServer",
    "statusDownloads",
    "getConfigValue",
    "getCollectorData",
    "getQueueData",
    "getPackageData",
}


class _Response:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self.body = deepcopy(body)
        self.headers = headers or {}

    def json(self):
        return self.body


class _Pyload:
    def __init__(self):
        self.version = "0.5.0"
        self.storage = "/downloads"
        self.folder_per_package = True
        # Folder and password of each deleted package, as pyLoad tells its scripts.
        self.scripts = []
        self.extract = dict(_EXTRACT)
        self.paused = False
        self.packages = []
        self.running = []
        self.calls = []
        # Function name to a status, "timeout" (never ran) or "lost" (ran, no answer).
        self.outcomes = {}
        self.next_id = 1

    def request(self, method, url, headers, params=None, json=None, **_):
        function = url.split("/api/", 1)[1]
        body = params if method == "GET" else json
        self.calls.append((function, deepcopy(body)))
        if headers["X-API-Key"] != _KEY:
            return _Response(401, {"error": "Invalid API key"})
        if (method == "GET") != (function in _READS):
            return _Response(405, {})
        outcome = self.outcomes.get(function)
        if isinstance(outcome, list):
            outcome = outcome.pop(0) if outcome else None
        if outcome == "timeout":
            raise requests.Timeout(_KEY)
        if isinstance(outcome, int):
            return _Response(outcome, {"error": "x"}, {"Retry-After": "1"})
        response = _Response(200, getattr(self, function)(**(body or {})))
        if outcome == "lost":
            raise requests.Timeout(_KEY)
        if response.body == "missing":
            return _Response(500, {"error": "Package does not exist"})
        return response

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def find(self, package_id):
        return next((p for p in self.packages if p["pid"] == package_id), None)

    # --- the API ---

    def getServerVersion(self):
        return self.version

    def statusServer(self):
        return {"pause": self.paused, "download": True}

    def statusDownloads(self):
        return self.running

    def getConfigValue(self, category, option, section="core"):
        return (
            getattr(self, option.replace("storage_folder", "storage"))
            if section == "core"
            else self.extract[option]
        )

    def getCollectorData(self):
        return [p for p in self.packages if p["dest"] == 0]

    def getQueueData(self):
        return [p for p in self.packages if p["dest"] == 1]

    def getPackageData(self, package_id):
        return self.find(package_id) or "missing"

    def addPackage(self, name, links, dest):
        package = {
            "pid": self.new_id(),
            "name": name,
            "folder": name.replace(" ", "_"),
            "password": "",
            "dest": dest,
            "links": [],
        }
        self.packages.append(package)
        self.addFiles(package["pid"], links)
        return package["pid"]

    def addFiles(self, package_id, links):
        for url in links:
            self.find(package_id)["links"].append(
                {
                    "fid": self.new_id(),
                    "url": url,
                    "name": url.rsplit("/", 1)[-1],
                    "plugin": "OneInvalidFolder" if "/folder/" in url else "OneInvalid",
                    "size": 0,
                    "status": QUEUED,
                }
            )

    def setPackageData(self, package_id, data):
        package = self.find(package_id)
        for key, value in data.items():
            package[key.removeprefix("_")] = value

    def deleteFiles(self, file_ids):
        for package in self.packages:
            package["links"] = [
                link for link in package["links"] if link["fid"] not in file_ids
            ]

    def deletePackages(self, package_ids):
        self.scripts += [
            (p["folder"], p["password"])
            for p in self.packages
            if p["pid"] in package_ids
        ]
        self.packages = [p for p in self.packages if p["pid"] not in package_ids]

    def pushToQueue(self, package_id):
        self.find(package_id)["dest"] = 1

    def setConfigValue(self, category, option, value, section):
        if section == "core":
            setattr(self, option, value)
        else:
            self.extract[option] = value

    # --- what happens inside pyLoad ---

    @property
    def queued(self):
        (package,) = self.getQueueData()
        return package

    def finish(self, status=FINISHED):
        """Load every link."""
        for link in self.queued["links"]:
            link.update(status=status, size=5)
        return self.queued["folder"]


class PyloadTestCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.config = {
            "url": "http://pyload.invalid:8000",
            "token": _KEY,
            "done_dir": "/downloads",
            "import_root": "/imports",
        }
        self.state = SimpleNamespace(
            values={
                "dbfile": str(Path(directory, "quasarr.db")),
                "user_agent": "Quasarr-test",
            }
        )
        self.enterContext(patch.dict(runtime_state.values, self.state.values))
        self.server = _Pyload()
        self.enterContext(
            patch.object(pyload_http.requests, "request", self.server.request)
        )
        self.sleep = Mock()
        clock = SimpleNamespace(monotonic=time.monotonic, sleep=self.sleep)
        self.enterContext(patch.object(pyload_http, "time", clock))
        self.enterContext(patch.object(pyload_http, "READ_TTL_SECONDS", 0))
        self.enterContext(patch.object(pyload_backend, "LINK_CHECK_TIMEOUT", 0))
        self.enterContext(patch.object(pyload_backend, "MISSING_TIMEOUT", 0))
        self.enterContext(patch.object(pyload_backend, "CLAIM_TIMEOUT", 0))
        self.enterContext(patch.object(pyload_backend, "EXTRACTION_IDLE_TIME", 0))
        self.enterContext(patch.object(pyload_backend, "_last_known", {}))
        self.enterContext(patch.object(pyload_backend, "_observed", Observations()))
        self.enterContext(patch.object(pyload_http, "_reads", {}))

    def backend(self):
        return PyloadBackend(self.state, dict(self.config))

    def submit(self, *urls, link_password="", archive_password=""):
        return self.backend().submit(
            DownloadRequest(_ID, _TITLE, urls, link_password, archive_password)
        )

    def start(self, *urls, **passwords):
        self.assertEqual("accepted", self.submit(*urls, **passwords).status)
        self.poll()
        return self.server.queued

    def poll(self, advance=True):
        snapshot = self.backend().snapshot(advance)
        rows = snapshot.queue + snapshot.history
        self.assertLessEqual(len(rows), 1)
        return rows[0] if rows else None

    def assertFailed(self, reason):
        row = self.poll()
        self.assertEqual("Failed", row["status"], row)
        self.assertIn(reason, str(row["fail_message"]))


class SubmissionTests(PyloadTestCase):
    def test_links_are_staged_under_a_marker_and_secrets_stay_out_of_the_db(self):
        self.assertTrue(
            self.submit(_PLAIN, _PLAIN, link_password="l", archive_password="arch-pw")
        )
        self.assertEqual("accepted", self.submit(_PLAIN).status)
        (package,) = self.server.packages
        self.assertEqual(0, package["dest"])
        self.assertRegex(package["folder"], r"^Quasarr-Example-Release--[0-9a-f]{32}$")
        self.assertRegex(package["password"], r"^\[quasarr-[^\]]+\]arch-pw$")
        self.assertEqual([_PLAIN], [link["url"] for link in package["links"]])
        # Links only follow once the package can be recognized.
        names = [name for name, _ in self.server.calls]
        self.assertLess(names.index("setPackageData"), names.index("addFiles"))
        db = Path(self.state.values["dbfile"]).read_bytes()
        for secret in (b"arch-pw", _PLAIN.encode(), _KEY.encode()):
            self.assertNotIn(secret, db)

        self.poll()
        self.assertEqual("arch-pw", self.server.queued["password"])

    def test_link_password_is_used_without_an_archive_password(self):
        self.assertEqual(
            "link-pw", self.start(_PLAIN, link_password="link-pw")["password"]
        )

    def test_refused_calls_leave_nothing_behind(self):
        for function in ("addPackage", "setPackageData", "addFiles"):
            with self.subTest(function):
                self.server.outcomes = {function: 403}
                self.assertEqual("unavailable", self.submit(_PLAIN).status)
                self.assertEqual([], self.server.packages)
                self.assertFalse(owns(self.state, _ID, include_removed=True))

    def test_package_is_found_again_when_its_creation_answer_is_lost(self):
        self.server.outcomes = {"addPackage": ["lost"]}
        self.assertEqual("accepted", self.submit(*_A, *_B).status)
        (package,) = self.server.packages
        self.assertEqual(_TITLE, package["name"])
        self.server.outcomes = {"addPackage": ["lost"]}
        self.poll()
        self.assertEqual(_A, [link["url"] for link in self.server.queued["links"]])
        (spare,) = self.server.getCollectorData()
        self.assertEqual(_B, [link["url"] for link in spare["links"]])

    def test_lost_answer_is_never_sent_again(self):
        self.server.outcomes = {"addFiles": "lost"}
        self.assertEqual("unknown", self.submit(_PLAIN).status)
        self.assertEqual("accepted", self.submit(_PLAIN).status)
        self.assertEqual(1, len(self.server.packages))
        self.poll()
        self.assertEqual(1, self.server.queued["dest"])

    def test_rate_limit_waits_instead_of_failing_the_grab(self):
        self.server.outcomes = {"addPackage": [429]}
        self.assertEqual("accepted", self.submit(_PLAIN).status)
        self.sleep.assert_called_once()

    def test_unready_server_and_invalid_links_are_refused(self):
        self.assertEqual("rejected", self.submit("ftp://x.invalid/a").status)
        self.server.extract["enabled"] = False
        self.assertEqual("unavailable", self.submit(_PLAIN).status)
        self.assertFalse(has_jobs(self.state))


class MirrorTests(PyloadTestCase):
    def test_offline_mirror_is_replaced_by_the_next_one(self):
        first = self.start(*_A, *_B, archive_password="pw")
        self.assertEqual(_A, [link["url"] for link in first["links"]])
        first["links"][1]["status"] = OFFLINE

        # A read that must not change anything does not report a failure either.
        self.assertEqual("Downloading", self.poll(advance=False)["status"])
        self.assertIs(first, self.server.queued)

        for _ in range(3):
            self.assertEqual("Downloading", self.poll()["status"])
        second = self.server.queued
        self.assertEqual(_B, [link["url"] for link in second["links"]])
        self.assertEqual("pw", second["password"])
        self.assertEqual([second], self.server.packages)
        # The files of the first mirror stay, so the next one gets its own folder.
        self.assertNotEqual(first["folder"], second["folder"])
        self.assertRegex(second["folder"], r"^Quasarr-Example-Release--[0-9a-f]{32}$")

        self.server.finish()
        self.assertEqual("/imports/" + second["folder"], self.poll()["storage"])

    def test_every_mirror_can_fail(self):
        first = self.start(*_A, *_B)
        first["links"][1]["status"] = OFFLINE
        for _ in range(3):
            self.poll()
        second = self.server.queued
        self.assertEqual(_B, [link["url"] for link in second["links"]])

        second["links"][0]["status"] = OFFLINE
        self.assertFailed("offline")

    def poll_overtaken_by(self, change):
        """Poll while something else happens between its read and its action."""
        read = pyload_http.PyloadHTTP.state
        before = []

        def outdated(http):
            state = deepcopy(read(http))
            with patch.object(pyload_http.PyloadHTTP, "state", read):
                change()
            before.extend(deepcopy(self.server.packages))
            return state

        with patch.object(pyload_http.PyloadHTTP, "state", outdated):
            self.poll()
        return before

    def test_outdated_failure_does_not_delete_the_mirror_started_since(self):
        # Even a failure of the new mirror is not the one the outdated poll saw.
        for status in (QUEUED, OFFLINE):
            with self.subTest(status=status):
                first = self.start(*_A, *_B, *_C)
                first["links"][1]["status"] = OFFLINE

                def switch(status=status):
                    for _ in range(3):
                        self.poll()
                    self.server.queued["links"][0]["status"] = status

                before = self.poll_overtaken_by(switch)
                self.assertEqual(before, self.server.packages)
                self.assertEqual(
                    _B, [link["url"] for link in self.server.queued["links"]]
                )
                # The third mirror is still parked, so there was one to switch to.
                self.assertEqual(1, len(self.server.getCollectorData()))

                # A current poll still replaces a failed mirror.
                self.server.queued["links"][0]["status"] = OFFLINE
                for _ in range(3):
                    self.poll()
                self.assertEqual(
                    _C, [link["url"] for link in self.server.queued["links"]]
                )
                self.assertTrue(self.backend().remove(_ID))

    def test_outdated_failure_does_not_delete_a_restarted_mirror(self):
        link = self.start(*_A, *_B)["links"][1]
        for status in (OFFLINE, TEMP_OFFLINE, FAILED):
            with self.subTest(status=status):
                link["status"] = status
                before = self.poll_overtaken_by(lambda: link.update(status=QUEUED))
                self.assertEqual(before, self.server.packages)

    def test_finished_mirror_drops_the_spare_one(self):
        self.start(*_A, *_B)
        self.assertEqual(2, len(self.server.packages))
        self.server.finish()
        self.assertEqual("Completed", self.poll()["status"])
        self.assertEqual([self.server.queued], self.server.packages)

    def test_refused_cleanup_of_the_spare_mirror_is_repeated(self):
        self.start(*_A, *_B)
        self.server.finish()
        self.server.outcomes = {"deletePackages": [429]}
        self.assertEqual("Completed", self.poll()["status"])
        self.assertEqual(2, len(self.server.packages))
        self.assertEqual("Completed", self.poll(advance=False)["status"])
        self.assertEqual(2, len(self.server.packages))
        self.assertEqual("Completed", self.poll()["status"])
        self.assertEqual([self.server.queued], self.server.packages)
        # Nothing is left, so further polls only read.
        self.server.calls.clear()
        self.poll()
        self.assertLessEqual({name for name, _ in self.server.calls}, _READS)

    def test_spare_cleanup_keeps_a_finished_package_moved_to_the_collector(self):
        self.start(*_A, *_B)
        finished = self.server.queued
        self.server.finish()
        self.server.outcomes = {"deletePackages": [429]}
        self.poll()
        finished["dest"] = 0
        self.poll()
        self.assertEqual([finished], self.server.packages)

    def test_outdated_spare_cleanup_leaves_a_started_mirror_alone(self):
        self.start(*_A, *_B)
        self.server.finish()
        self.server.outcomes = {"deletePackages": [429]}
        self.poll()
        (spare,) = self.server.getCollectorData()
        before = self.poll_overtaken_by(lambda: spare.update(dest=1))
        self.assertEqual(before, self.server.packages)

    def test_failed_start_repeats_with_all_mirrors(self):
        self.submit(*_A, *_B)
        self.server.outcomes = {"deleteFiles": ["timeout"]}
        self.poll()
        self.assertEqual([], self.server.getQueueData())
        self.server.outcomes = {}
        for _ in range(3):
            self.poll()
        self.assertEqual(_A, [link["url"] for link in self.server.queued["links"]])
        (spare,) = self.server.getCollectorData()
        self.assertEqual(_B, [link["url"] for link in spare["links"]])

    def test_checked_and_known_hosters_go_first(self):
        self.submit(*_A, *_B)
        for link in self.server.packages[0]["links"][:2]:
            link["plugin"] = "DefaultPlugin"
        self.poll()
        self.assertEqual(_B, [link["url"] for link in self.server.queued["links"]])

    def test_unchecked_links_wait_and_a_paused_server_never_times_out(self):
        with patch.object(pyload_backend, "LINK_CHECK_TIMEOUT", 60):
            self.submit(_PLAIN)
            self.poll()
            self.assertEqual([], self.server.getQueueData())
            self.server.packages[0]["links"][0]["status"] = ONLINE
            self.server.paused = True
            self.assertIn("Paused", self.poll()["filename"])
            self.assertEqual([], self.server.getQueueData())
            self.server.paused = False
            self.poll()
        self.assertEqual(1, self.server.queued["dest"])

    def test_folder_links_are_skipped(self):
        started = self.start(_FOLDER, *_B)
        self.assertEqual(_B, [link["url"] for link in started["links"]])
        self.assertEqual([started], self.server.packages)

    def test_release_with_only_folder_links_fails(self):
        self.submit(_FOLDER)
        self.assertFailed("folder links")
        self.assertTrue(self.backend().remove(_ID))

    def test_folder_opened_by_pyload_is_merged(self):
        self.submit(_FOLDER)
        (package,) = self.server.packages
        opened = self.server.addPackage("Opened", _A, 0)
        self.server.setPackageData(opened, {"password": package["password"]})
        self.server.deletePackages([package["pid"]])
        for _ in range(2):
            self.poll()
        folder = self.server.finish()
        self.assertEqual(f"/imports/{folder}", self.poll()["storage"])
        self.assertEqual(_A, [link["url"] for link in self.server.queued["links"]])


class ProgressTests(PyloadTestCase):
    def test_download_extraction_and_import(self):
        package = self.start(*_A)
        for link in package["links"]:
            link.update(status=12, size=100)
        self.server.running = [
            {"fid": link["fid"], "bleft": 50, "size": 100, "speed": 1}
            for link in package["links"]
        ]
        self.assertEqual(50, self.poll()["percentage"])
        self.server.finish(PROCESSING)
        self.assertIn("Extracting", self.poll()["filename"])
        folder = self.server.finish()
        row = self.poll()
        self.assertEqual(
            ("Completed", f"/imports/{folder}", 10),
            (row["status"], row["storage"], row["bytes"]),
        )
        # Clearing finished packages in pyLoad or an outage changes nothing.
        self.server.packages.clear()
        self.assertEqual("Completed", self.poll()["status"])
        self.server.outcomes = {"getCollectorData": "timeout"}
        self.assertEqual("Completed", self.poll()["status"])

    def test_time_left_comes_from_size_and_speed(self):
        package = self.start(*_A)
        first, second = package["links"]
        first.update(status=12, size=1000)

        def left(speed):
            self.server.running = [
                {"fid": first["fid"], "bleft": 400, "size": 1000, "speed": speed}
            ]
            return self.poll()["timeleft"]

        # The size of a link that has not started is not known yet.
        self.assertEqual("23:59:59", left(100))
        second["size"] = 1000
        self.assertEqual("00:00:14", left(100))
        self.assertEqual("23:59:59", left(0))

    def test_archives_are_done_once_pyload_has_nothing_left_to_extract(self):
        self.start(*_A)
        self.server.finish()
        with patch.object(pyload_backend, "EXTRACTION_IDLE_TIME", 60):
            self.assertIn("Extracting", self.poll()["filename"])
        # pyLoad extracts one package after the other.
        other = self.server.addPackage("Other", [_PLAIN], 0)
        self.server.find(other)["links"][0]["status"] = PROCESSING
        self.assertIn("Extracting", self.poll()["filename"])
        self.server.deletePackages([other])
        self.assertEqual("Completed", self.poll()["status"])

    def test_plain_files_are_done_with_the_download(self):
        self.start(_PLAIN)
        self.server.finish()
        with patch.object(pyload_backend, "EXTRACTION_IDLE_TIME", 60):
            self.assertEqual("Completed", self.poll()["status"])

    def test_failed_link_does_not_expose_native_detail(self):
        self.start(_PLAIN)["links"][0].update(status=FAILED, error="secret detail")
        self.assertFailed("download failed")
        self.assertNotIn("secret detail", str(self.backend().snapshot()))

    def test_package_deleted_in_pyload_fails(self):
        self.start(_PLAIN)
        self.server.packages.clear()
        with patch.object(pyload_backend, "MISSING_TIMEOUT", 60):
            self.assertEqual("Downloading", self.poll()["status"])
        self.assertFailed("no longer in pyLoad")

    def test_outage_is_reported_and_keeps_the_last_record(self):
        self.start(_PLAIN)
        self.poll()
        self.server.outcomes = {"getCollectorData": "timeout"}
        snapshot = self.backend().snapshot()
        self.assertFalse(snapshot.available)
        self.assertEqual(1, len(snapshot.queue))
        self.assertEqual(1, len(snapshot.records))

    def test_without_jobs_the_known_health_answers_without_a_request(self):
        for health, available in (
            (None, True),
            ({"configured": True, "reachable": False, "ready": False}, False),
            ({"configured": True, "reachable": True, "ready": False}, True),
            ({"configured": True, "reachable": True, "ready": True}, True),
        ):
            with self.subTest(health=health):
                self.state.values["pyload_health"] = health
                self.assertEqual(available, self.backend().snapshot().available)
        self.assertEqual([], self.server.calls)

    def test_failure_reports_the_total_size(self):
        for status in (OFFLINE, FAILED):
            with self.subTest(status=status):
                first, second = self.start(*_A)["links"]
                first.update(status=FINISHED, size=5)
                second.update(status=status, size=7)
                (record,) = self.backend().snapshot().records
                self.assertEqual("failed", record["state"])
                self.assertEqual(12, record["details"]["bytesTotal"])
                self.assertEqual(5, record["details"]["bytesLoaded"])
                self.assertTrue(self.backend().remove(_ID))

    def test_changed_download_folder_never_completes_a_job(self):
        self.start(*_A)
        self.server.finish()
        for folder in ("/elsewhere", "", None):
            with self.subTest(folder=folder):
                self.server.storage = folder
                snapshot = self.backend().snapshot()
                self.assertFalse(snapshot.available)
                self.assertEqual([], snapshot.history)
        self.server.storage = "/downloads/"
        self.assertEqual("Completed", self.poll()["status"])

    def test_shared_reads_cost_one_request_for_the_folder(self):
        self.start(_PLAIN)
        self.server.calls.clear()
        with patch.object(pyload_http, "READ_TTL_SECONDS", 10):
            for _ in range(5):
                self.poll()
        self.assertEqual(
            ["getCollectorData", "getQueueData", "statusServer", "getConfigValue"],
            [name for name, _ in self.server.calls],
        )

    def test_too_many_requests_is_not_an_outage(self):
        self.start(_PLAIN)
        self.poll()
        self.server.outcomes = {"getCollectorData": 429}
        self.assertTrue(self.backend().snapshot().available)
        self.sleep.assert_not_called()


class RateLimitTests(PyloadTestCase):
    def test_a_grab_that_waits_is_not_reported_as_lost(self):
        def poll_while_waiting(_):
            self.assertIn("Awaiting pyLoad confirmation", self.poll()["filename"])

        self.sleep.side_effect = poll_while_waiting
        for function in ("addPackage", "setPackageData", "addFiles"):
            with (
                self.subTest(function),
                patch.object(pyload_backend, "CLAIM_TIMEOUT", 360),
            ):
                self.server.outcomes = {function: [429]}
                self.assertEqual("accepted", self.submit(_PLAIN).status)
            self.assertTrue(self.backend().remove(_ID))
        self.assertEqual(3, self.sleep.call_count)

    def test_mirror_switch_never_waits_and_survives_every_refused_call(self):
        real, refused = self.server.request, []

        def refuse_each_call_once(method, url, headers, **kwargs):
            function = url.rsplit("/", 1)[1]
            if function not in refused:
                refused.append(function)
                return _Response(429, {"error": "x"}, {"Retry-After": "60"})
            return real(method, url, headers, **kwargs)

        self.start(*_A, *_B)["links"][0]["status"] = OFFLINE
        self.poll()  # a good read to fall back to
        with patch.object(pyload_http.requests, "request", refuse_each_call_once):
            for _ in range(20):
                self.assertNotIn("unavailable", self.poll()["filename"])
        self.assertLessEqual({"getPackageData", "pushToQueue"}, set(refused))
        self.assertEqual(set(_B), {link["url"] for link in self.server.queued["links"]})
        self.assertEqual(1, len(self.server.packages))
        self.sleep.assert_not_called()


class StaleReadTests(PyloadTestCase):
    def test_idle_time_counts_only_between_real_reads(self):
        now = [1000.0]
        clock = SimpleNamespace(
            monotonic=lambda: now[0], time=time.time, sleep=self.sleep
        )
        self.start(*_A)
        self.server.finish()
        with (
            patch.object(pyload_backend, "time", clock),
            patch.object(pyload_http, "time", clock),
            patch.object(pyload_backend, "EXTRACTION_IDLE_TIME", 30),
        ):
            self.assertIn("Extracting", self.poll()["filename"])
            # pyLoad starts to extract, but refuses to be read for a while.
            self.server.finish(PROCESSING)
            self.server.outcomes = {"getCollectorData": 429}
            for _ in range(5):
                now[0] += 11
                self.assertIn("Extracting", self.poll()["filename"])
            self.server.outcomes = {}
            now[0] += 11
            self.assertIn("Extracting", self.poll()["filename"])
            self.server.finish()
            self.assertIn("Extracting", self.poll()["filename"])
            now[0] += 31
            self.assertEqual("Completed", self.poll()["status"])

    def poll_through_an_outage(self, outcomes, timeout, storage="/downloads"):
        """Poll before, during and after an outage, then until the time is up."""
        now = [1000.0]
        clock = SimpleNamespace(
            monotonic=lambda: now[0], time=time.time, sleep=self.sleep
        )
        with (
            patch.object(pyload_backend, "time", clock),
            patch.object(pyload_http, "time", clock),
            patch.object(pyload_http, "_reads", {}),
            patch.object(pyload_backend, timeout, 30),
        ):
            self.assertTrue(self.backend().snapshot().available)
            now[0] += 20
            self.server.outcomes, self.server.storage = outcomes, storage
            self.assertFalse(self.backend().snapshot().available)
            # Too many requests must not bring back the read from before.
            now[0] += 5
            self.server.outcomes = {"getCollectorData": 429}
            self.server.storage = "/downloads"
            self.poll()
            now[0] += 15
            self.server.outcomes = {}
            self.assertNotIn("unavailable", self.poll()["filename"])
            now[0] += 29
            self.assertEqual("Downloading", self.poll()["status"])
            now[0] += 2
            return self.poll()

    def test_an_outage_restarts_the_extraction_idle_time(self):
        for outcomes, storage in (
            ({"getCollectorData": "timeout"}, "/downloads"),
            ({"statusServer": 503}, "/downloads"),
            ({"getConfigValue": 401}, "/downloads"),
            ({}, "/elsewhere"),
        ):
            with self.subTest(outcomes=outcomes, storage=storage):
                self.start(*_A)
                self.server.finish()
                row = self.poll_through_an_outage(
                    outcomes, "EXTRACTION_IDLE_TIME", storage
                )
                self.assertEqual("Completed", row["status"])
                self.assertTrue(self.backend().remove(_ID))

    def test_an_outage_restarts_the_missing_time(self):
        self.start(_PLAIN)
        self.server.packages.clear()
        row = self.poll_through_an_outage(
            {"getQueueData": "timeout"}, "MISSING_TIMEOUT"
        )
        self.assertEqual("Failed", row["status"])

    def test_an_invalid_read_restarts_the_extraction_idle_time(self):
        self.start(*_A)
        self.server.finish()
        now = [1000.0]
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=self.sleep)
        folder = self.server.queued["folder"]
        with (
            patch.object(pyload_http, "_reads", {}),
            patch.object(pyload_http, "time", clock),
            patch.object(pyload_backend, "EXTRACTION_IDLE_TIME", 30),
        ):
            self.assertIn("Extracting", self.poll()["filename"])
            now[0] += 20
            # Another package in the folder makes the read ambiguous for this job.
            foreign = self.server.addPackage("Foreign", [], 0)
            self.server.setPackageData(foreign, {"_folder": folder})
            self.assertIn("unavailable", self.poll()["filename"])
            self.server.deletePackages([foreign])
            now[0] += 20
            self.assertIn("Extracting", self.poll()["filename"])
            now[0] += 31
            self.assertEqual("Completed", self.poll()["status"])


class RemovalTests(PyloadTestCase):
    @property
    def cleaned(self):
        """Folders the script from the help page deletes."""
        return [
            folder
            for folder, password in self.server.scripts
            if password.endswith("[quasarr-delete]")
        ]

    def test_files_are_deleted_only_when_asked(self):
        for delete_files in (True, False):
            with self.subTest(delete_files):
                self.server.scripts.clear()
                self.start(_PLAIN, archive_password="pw")
                folder = self.server.finish()
                self.poll()
                self.assertTrue(self.backend().remove(_ID, delete_files))
                self.assertEqual([folder] if delete_files else [], self.cleaned)

    def test_files_of_a_package_cleared_in_pyload_are_deleted(self):
        self.start(_PLAIN)
        folder = self.server.finish()
        self.assertEqual("Completed", self.poll()["status"])
        self.server.packages.clear()
        self.assertTrue(self.backend().remove(_ID))
        self.assertEqual([folder], self.cleaned)
        self.assertEqual([], self.server.packages)

    def test_partial_files_of_a_package_deleted_in_pyload_are_deleted(self):
        folder = self.start(_PLAIN)["folder"]
        self.server.packages.clear()
        self.assertTrue(self.backend().remove(_ID))
        self.assertEqual([folder], self.cleaned)

    def test_files_are_deleted_after_a_refused_cleanup_of_a_cleared_package(self):
        for function in ("setPackageData", "deletePackages"):
            with self.subTest(function):
                self.server.scripts.clear()
                self.start(_PLAIN)
                folder = self.server.finish()
                self.poll()
                self.server.packages.clear()
                self.server.outcomes = {function: [429]}
                self.assertFalse(self.backend().remove(_ID))
                self.assertIsNone(self.poll())
                self.assertEqual([folder], self.cleaned)
                self.assertEqual([], self.server.packages)

    def test_files_of_a_package_moved_to_the_collector_are_deleted(self):
        package = self.start(_PLAIN)
        package["dest"] = 0
        self.assertTrue(self.backend().remove(_ID))
        self.assertEqual([package["folder"]], self.cleaned)

    def test_choice_about_files_outlives_a_refused_removal(self):
        for delete_files in (True, False):
            for function in ("setPackageData", "deletePackages"):
                with self.subTest(f"{function} {delete_files}"):
                    self.server.scripts.clear()
                    self.start(*_A, *_B)
                    folder = self.server.finish(QUEUED)
                    self.server.outcomes = {function: [429]}
                    self.backend().remove(_ID, delete_files)
                    self.server.outcomes = {}
                    self.poll()
                    self.assertFalse(has_jobs(self.state))
                    self.assertEqual([], self.server.packages)
                    self.assertEqual([folder] if delete_files else [], self.cleaned)

    def test_keep_files_clears_a_failed_mirror_deletion_marker(self):
        first = self.start(*_A, *_B)
        first["links"][1]["status"] = OFFLINE
        self.server.outcomes = {"deletePackages": [429]}
        self.poll()
        self.assertTrue(first["password"].endswith("[quasarr-delete]"))
        self.assertTrue(self.backend().remove(_ID, delete_files=False))
        self.assertEqual([], self.cleaned)

    def test_files_of_a_failed_mirror_are_deleted(self):
        first = self.start(*_A, *_B)
        first["links"][1]["status"] = OFFLINE
        for _ in range(3):
            self.poll()
        self.assertEqual([first["folder"]], self.cleaned)
        self.assertNotIn(self.server.queued["folder"], self.cleaned)

    def test_script_from_the_help_page_deletes_only_marked_job_folders(self):
        with patch.object(
            help_page, "render_centered_html", side_effect=lambda page, *_, **__: page
        ):
            page = help_page.render_help()
        script = html.unescape(
            re.search(r'<code id="pyload-script">(#!/bin/sh.*?)</code>', page, re.S)[1]
        )
        job = new_job_folder("Quasarr-", _TITLE)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "quasarr.sh"
        path.write_text(script, encoding="utf-8")
        for folder, password, deleted in (
            (job, "[quasarr-0][quasarr-delete]", True),
            (job, "[quasarr-0]", False),
            (job, "", False),
            (job, "secret[quasarr-delete]", False),
            ("Holiday photos", "[quasarr-0][quasarr-delete]", False),
            ("Quasarr-own--files", "[quasarr-0][quasarr-delete]", False),
            (f"Quasarr-own--{'z' * 32}", "[quasarr-0][quasarr-delete]", False),
            # Only the folder itself counts, not the ones above it.
            (f"{job}/Holiday photos", "[quasarr-0][quasarr-delete]", False),
        ):
            with self.subTest(folder=folder, password=password):
                target = root / folder
                target.mkdir(parents=True, exist_ok=True)
                (target / "file.mkv").touch()
                subprocess.run(["sh", path, "1", _TITLE, target, password], check=True)
                self.assertEqual(not deleted, target.exists())
        self.assertTrue(path.exists())

    def test_removal_deletes_only_the_own_packages(self):
        self.start(*_A, *_B)
        foreign = self.server.addPackage("Foreign", [_PLAIN], 1)
        self.server.packages.sort(key=lambda package: package["pid"] == foreign)
        self.assertTrue(self.backend().remove(_ID))
        self.assertTrue(self.backend().remove(_ID))
        self.assertEqual([foreign], [p["pid"] for p in self.server.packages])
        self.assertFalse(has_jobs(self.state))
        self.assertTrue(owns(self.state, _ID, include_removed=True))

    def test_removal_waits_for_extraction(self):
        self.start(*_A)
        self.server.finish(PROCESSING)
        self.assertFalse(self.backend().remove(_ID))
        self.assertEqual(1, len(self.server.packages))
        self.server.finish()
        self.assertTrue(self.backend().remove(_ID))
        self.assertEqual([], self.server.packages)

    def test_polling_finishes_a_refused_removal(self):
        self.start(*_A)
        self.server.finish(PROCESSING)
        self.assertFalse(self.backend().remove(_ID))
        self.assertIn("Removal pending", self.poll()["filename"])
        self.assertEqual(1, len(self.server.packages))
        self.server.finish()
        self.assertIsNotNone(self.poll(advance=False))
        self.assertIsNone(self.poll())
        self.assertEqual([], self.server.packages)

    def test_removal_during_an_outage_is_kept_and_finished_later(self):
        self.start(_PLAIN)
        self.server.finish()
        self.assertEqual("Completed", self.poll()["status"])
        with patch.object(
            pyload_http.requests, "request", side_effect=requests.ConnectionError
        ):
            self.assertFalse(self.backend().remove(_ID))
            self.assertIn("Removal pending", self.poll()["filename"])
        self.assertFalse(holds_server(self.state))
        self.assertIsNone(self.poll())
        self.assertEqual([], self.server.packages)

    def test_removal_waits_while_the_download_folder_differs(self):
        folder = self.start(_PLAIN)["folder"]
        self.server.storage = "/elsewhere"
        self.assertFalse(self.backend().remove(_ID))
        self.assertIn("Removal pending", self.poll()["filename"])
        self.assertEqual(1, len(self.server.packages))
        self.assertEqual([], self.cleaned)
        self.server.storage = "/downloads"
        self.assertIsNone(self.poll())
        self.assertEqual([folder], self.cleaned)

    def test_failed_mirror_stays_if_the_folder_changed_after_the_poll(self):
        self.start(*_A, *_B)["links"][1]["status"] = OFFLINE
        read = pyload_http.PyloadHTTP.state

        def outdated(http):
            state = read(http)
            self.server.storage = "/elsewhere"
            return state

        with patch.object(pyload_http.PyloadHTTP, "state", outdated):
            self.poll()
        self.assertEqual([], self.cleaned)
        self.assertEqual(2, len(self.server.packages))

    def test_rate_limited_removal_is_finished_by_polling(self):
        for function in ("getCollectorData", "deletePackages"):
            with self.subTest(function):
                self.start(_PLAIN)
                self.server.outcomes = {function: [429]}
                self.assertFalse(self.backend().remove(_ID))
                self.assertIsNone(self.poll())
                self.assertEqual([], self.server.packages)
        self.sleep.assert_not_called()

    def test_removal_before_arrival_is_remembered(self):
        for delete_files in (True, False):
            with (
                self.subTest(delete_files),
                patch.object(pyload_backend, "CLAIM_TIMEOUT", 360),
            ):
                self.server.scripts.clear()
                self.server.outcomes = {"addFiles": "lost"}
                self.assertEqual("unknown", self.submit(_PLAIN).status)
                self.server.outcomes = {}
                late, self.server.packages = self.server.packages, []
                self.assertFalse(self.backend().remove(_ID, delete_files))
                self.assertEqual("rejected", self.submit(_PLAIN).status)
                self.assertIn("Removal pending", self.poll()["filename"])
                self.server.packages = late
                self.assertIsNone(self.poll())
                self.assertEqual([], self.server.packages)
                self.assertFalse(has_jobs(self.state))
                self.assertEqual(int(delete_files), len(self.cleaned))
                self.assertNotIn("pushToQueue", [n for n, _ in self.server.calls])

    def test_removal_during_a_grab_leaves_nothing_behind(self):
        real = self.server.request
        for function in ("addPackage", "setPackageData", "addFiles"):
            for ran in (False, True):
                for delete_files in (True, False):
                    removed = []

                    def remove_meanwhile(
                        method,
                        url,
                        function=function,
                        ran=ran,
                        delete_files=delete_files,
                        removed=removed,
                        **kwargs,
                    ):
                        now = url.endswith(f"/{function}") and not removed
                        if now and not ran:
                            removed.append(None)
                            removed[0] = self.backend().remove(_ID, delete_files)
                        response = real(method, url, **kwargs)
                        if now and ran:
                            removed.append(None)
                            removed[0] = self.backend().remove(_ID, delete_files)
                        return response

                    with (
                        self.subTest(f"{function} {ran} {delete_files}"),
                        patch.object(pyload_backend, "CLAIM_TIMEOUT", 360),
                        patch.object(pyload_http.requests, "request", remove_meanwhile),
                    ):
                        self.server.scripts.clear()
                        self.assertEqual("unknown", self.submit(_PLAIN).status)
                        self.assertEqual(1, len(removed))
                        self.assertIsNone(self.poll())
                        self.assertEqual([], self.server.packages)
                        self.assertFalse(has_jobs(self.state))
                        if not delete_files:
                            self.assertEqual([], self.cleaned)
        self.assertNotIn("pushToQueue", [name for name, _ in self.server.calls])

    def test_removal_that_races_with_the_grab_is_not_lost(self):
        self.server.outcomes = {"addFiles": "lost"}
        self.submit(_PLAIN)
        backend, change = self.backend(), PyloadBackend._change
        outcomes = [False]

        def lose_once(job, *args, **kwargs):
            return outcomes.pop() if outcomes else change(backend, job, *args, **kwargs)

        with patch.object(backend, "_change", lose_once):
            self.assertTrue(backend.remove(_ID))
        self.assertEqual([], self.server.packages)

    def replace(self, *urls):
        """Let another worker finish the removal and grab the release again."""
        old = pyload_backend.pyload_store.jobs(self.state, _ID)[0]
        pyload_backend.pyload_store.transition(self.state, old, "removed")
        self.assertEqual("accepted", self.submit(*urls).status)
        new = pyload_backend.pyload_store.jobs(self.state, _ID)[0]
        self.assertNotEqual(old["nonce"], new["nonce"])
        return new

    def assertUntouched(self, job):
        (current,) = pyload_backend.pyload_store.jobs(self.state, _ID)
        self.assertEqual(tuple(job), tuple(current))
        self.assertIsNotNone(self.server.find(job["native_id"]))

    def test_stale_poll_does_not_remove_a_new_grab(self):
        self.start(_PLAIN)
        self.server.outcomes = {"deletePackages": [429]}
        self.assertFalse(self.backend().remove(_ID))
        backend = self.backend()
        (stale,) = pyload_backend.pyload_store.jobs(self.state, _ID)
        state = backend.http.state()
        new = self.replace(_PLAIN)
        self.assertFalse(backend._resume_removal(stale, state))
        self.assertUntouched(new)

    def test_removal_retry_does_not_remove_a_new_grab(self):
        self.start(_PLAIN)
        backend, new = self.backend(), []

        def replaced_meanwhile(*_, **__):
            # Only the first attempt loses. A second one would hit the new job.
            backend._change = change
            new.append(self.replace(_PLAIN))
            return False

        change, backend._change = backend._change, replaced_meanwhile
        self.assertFalse(backend.remove(_ID))
        self.assertUntouched(new[0])

    def test_stale_spare_cleanup_leaves_a_new_grab_alone(self):
        self.start(*_A, *_B)
        self.server.finish()
        self.server.outcomes = {"deletePackages": [429]}
        self.poll()
        (stale,) = pyload_backend.pyload_store.jobs(self.state, _ID)
        backend = self.backend()
        state = backend.http.state()
        new = self.replace(*_A, *_B)
        before = deepcopy(self.server.packages)
        backend._drop_spare(stale, state["packages"])
        self.assertUntouched(new)
        self.assertEqual(before, self.server.packages)

    def test_stale_poll_steps_leave_a_new_grab_alone(self):
        for step in ("_merge", "_start", "_next_mirror"):
            with self.subTest(step):
                self.start(*_A, *_B)
                (stale,) = pyload_backend.pyload_store.jobs(self.state, _ID)
                self.server.packages.clear()
                new = self.replace(*_A, *_B)
                args = [stale]
                if step == "_next_mirror":
                    self.poll()
                    (new,) = pyload_backend.pyload_store.jobs(self.state, _ID)
                    args.append(self.server.queued["pid"])
                if step == "_merge":
                    opened = self.server.addPackage("Opened folder", [_PLAIN], 0)
                    self.server.setPackageData(
                        opened, {"password": f"[quasarr-{new['nonce']}]"}
                    )
                before = deepcopy(self.server.packages)
                getattr(self.backend(), step)(*args)
                self.assertUntouched(new)
                self.assertEqual(before, self.server.packages)
                self.assertTrue(self.backend().remove(_ID))

    def test_grab_removed_or_replaced_meanwhile_withdraws_only_itself(self):
        store, real = pyload_backend.pyload_store, self.server.request
        for function in ("addPackage", "setPackageData", "addFiles"):
            for replaced in (False, True):
                claims = []

                def interfere(
                    method,
                    url,
                    function=function,
                    replaced=replaced,
                    claims=claims,
                    **kwargs,
                ):
                    if function == "addFiles" and url.endswith("/addFiles"):
                        response = _Response(429, {}, {"Retry-After": "1"})
                    else:
                        response = real(method, url, **kwargs)
                    if url.endswith(f"/{function}") and not claims:
                        (old,) = store.jobs(self.state, _ID)
                        claims.append(old)
                        store.transition(self.state, old, "removed")
                        if replaced:
                            new = store.claim(
                                self.state,
                                _ID,
                                _TITLE,
                                self.backend().instance,
                                new_job_folder("Quasarr-", _TITLE),
                            )
                            # A removal of the new grab is not this one's to finish.
                            store.transition(self.state, new, "removing_package")
                    return response

                with (
                    self.subTest(function=function, replaced=replaced),
                    patch.object(pyload_http.requests, "request", interfere),
                ):
                    self.assertEqual("unknown", self.submit(_PLAIN).status)
                    self.assertEqual([], self.server.packages)
                    jobs = store.jobs(self.state, _ID)
                    if replaced:
                        self.assertNotEqual(claims[0]["nonce"], jobs[0]["nonce"])
                        self.assertEqual("removing_package", jobs[0]["state"])
                        store.drop_removals(self.state)
                    else:
                        self.assertEqual([], jobs)

    def test_removal_of_a_grab_that_never_arrived_ends(self):
        self.server.outcomes = {"addFiles": "lost"}
        self.submit(_PLAIN)
        self.server.packages.clear()
        with patch.object(pyload_backend, "CLAIM_TIMEOUT", 360):
            self.assertFalse(self.backend().remove(_ID, delete_files=False))
            self.assertIsNotNone(self.poll())
        self.assertIsNone(self.poll())
        self.assertFalse(has_jobs(self.state))
        self.server.outcomes = {}
        self.assertEqual("accepted", self.submit(_PLAIN).status)

    def test_outage_and_foreign_package_in_the_folder_block_removal(self):
        package = self.start(_PLAIN)
        self.server.outcomes = {"getQueueData": "timeout"}
        self.assertFalse(self.backend().remove(_ID))
        self.server.outcomes = {}
        foreign = self.server.addPackage("Foreign", [], 0)
        self.server.setPackageData(foreign, {"_folder": package["folder"].upper()})
        self.assertFalse(self.backend().remove(_ID))
        self.assertEqual(2, len(self.server.packages))

    def test_changed_instance_is_never_touched(self):
        self.start(_PLAIN)
        self.config["url"] = "http://other.invalid"
        self.assertFalse(self.backend().remove(_ID))
        self.assertEqual("Downloading", self.poll()["status"])
        self.assertEqual(1, len(self.server.packages))


class ConfigTests(PyloadTestCase):
    def reason(self, **changes):
        health = validate_config({**self.config, **changes})
        self.assertFalse(health["ready"])
        self.assertNotIn(_KEY, str(health))
        return str(health["reason"])

    def test_ready_server(self):
        health = validate_config({**self.config, "done_dir": ""})
        self.assertTrue(health["ready"], health)
        self.assertEqual("/downloads", health["done_dir"])

    def test_every_requirement_has_its_own_reason(self):
        self.assertIn("base URL", self.reason(url="nonsense"))
        self.assertIn("valid pyLoad API key", self.reason(token=""))
        self.assertIn("rejected the API key", self.reason(token="pl_other"))
        self.assertIn("absolute", self.reason(import_root="relative"))
        self.assertIn("folder changed", self.reason(done_dir="/elsewhere"))
        for option, text in (
            ("enabled", "Activate"),
            ("waitall", "waiting"),
            ("destination", "empty"),
            ("delete", "archive cleanup"),
            ("deltotrash", "archive cleanup"),
        ):
            with self.subTest(option):
                value = _EXTRACT[option]
                self.server.extract[option] = "/other" if value == "" else not value
                self.assertIn(text, self.reason())
                self.server.extract[option] = value

    def test_folder_per_package_is_required(self):
        self.server.folder_per_package = False
        self.assertIn("folder for each package", self.reason())

    def test_pyload_is_set_up_without_the_user(self):
        self.server.folder_per_package = False
        self.server.extract = {
            "enabled": False,
            "waitall": True,
            "destination": "/other",
            "delete": False,
            "deltotrash": True,
            "overwrite": False,
        }
        self.server.outcomes = {"setConfigValue": 401}
        self.assertFalse(validate_config(self.config, configure=True)["ready"])
        self.server.outcomes = {}
        # A plain check never changes anything.
        self.reason()
        self.server.calls.clear()
        self.assertTrue(validate_config(self.config, configure=True)["ready"])
        self.assertTrue(self.server.folder_per_package)
        self.assertEqual({**_EXTRACT, "overwrite": False}, self.server.extract)
        changed = [body for name, body in self.server.calls if name == "setConfigValue"]
        # Activating starts the plugin, so its settings have to be there before.
        self.assertEqual("enabled", changed[-1]["option"])
        self.server.calls.clear()
        self.assertTrue(validate_config(self.config, configure=True)["ready"])
        self.assertNotIn("setConfigValue", [name for name, _ in self.server.calls])

    def test_a_change_counts_only_once_pyload_reports_it(self):
        self.server.extract["waitall"] = True
        with patch.object(self.server, "setConfigValue", lambda **_: None):
            health = validate_config(self.config, configure=True)
        self.assertFalse(health["ready"])
        self.assertIn("waiting", str(health["reason"]))
        # The answer is lost, but pyLoad made the change.
        self.server.outcomes = {"setConfigValue": "lost"}
        self.assertTrue(validate_config(self.config, configure=True)["ready"])

    def test_only_the_selected_server_is_set_up_until_it_is_ready(self):
        checks = []
        answers = iter((False, True, True, False, True))
        selected = iter(("pyload", "pyload", "pyload", "pyload", "haul"))

        def validate(config, configure):
            checks.append(configure)
            return {
                "configured": True,
                "reachable": True,
                "ready": next(answers),
                "reason": "",
            }

        module = SimpleNamespace(validate_config=validate, has_jobs=lambda _: True)
        with (
            patch.object(lifecycle, "selected_backend", lambda _: next(selected)),
            patch.object(lifecycle.shared_state, "update"),
            patch.object(
                lifecycle,
                "time",
                Mock(sleep=Mock(side_effect=[None] * 4 + [KeyboardInterrupt])),
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            lifecycle._watch_server(
                "pyload",
                "pyload_health",
                module,
                lambda _: self.config,
                "failed",
                lifecycle.server_status_fields,
                lambda _: None,
                60,
            )
        self.assertEqual([True, True, False, False, False], checks)

    def test_old_versions_and_missing_permissions(self):
        self.server.version = "0.4.20"
        self.assertIn("0.4 is not supported", self.reason())
        self.server.version = "0.5.0"
        self.server.outcomes = {"getServerVersion": 404}
        self.assertIn("0.4 is not supported", self.reason())
        self.server.outcomes = {"getServerVersion": "timeout"}
        self.assertIn("unavailable", self.reason())


class FileTests(unittest.TestCase):
    def test_archive_names(self):
        for name in ("a.rar", "a.r00", "a.7z.001", "a.zip", "a.tar.gz"):
            self.assertTrue(archive_name(name), name)
        for name in ("a.mkv", "a.nfo", "a.part1"):
            self.assertFalse(archive_name(name), name)

    def test_folder_is_one_segment_that_pyload_keeps(self):
        self.assertRegex(
            new_job_folder("Quasarr-", "../../Example: Release"),
            r"^Quasarr-Example-Release--[0-9a-f]{32}$",
        )

    def test_backend_never_touches_the_file_system(self):
        for module in (pyload_backend, pyload_http):
            for name in ("os", "shutil", "open", "Path"):
                self.assertFalse(hasattr(module, name), f"{module.__name__}.{name}")


if __name__ == "__main__":
    unittest.main()
