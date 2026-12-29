"""A busy browser means "not now": nothing failed and no site is at fault."""

import sys
import time
import types
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests

from quasarr import search
from quasarr.downloads import download
from quasarr.providers import cloudflare, hostname_issues, solver_transport
from quasarr.providers.hostname_issues import BrowserBusyError
from quasarr.search.sources.helpers import custom_source

URL = "unix+json://%2Ftmp%2Fbrowser.invalid.sock/command"
PAGE = "https://source.invalid/release/"


class BrowserBusyTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        ipc = types.ModuleType("quasarr_local_ipc")

        def request(_method, _url, **kwargs):
            self.commands.append(kwargs["json"]["cmd"])
            response = requests.Response()
            response.status_code = 429
            return response

        ipc.request = request
        self.warn = MagicMock()
        for patcher in (
            patch.dict(sys.modules, {"quasarr_local_ipc": ipc}),
            patch.dict("os.environ", {"QUASARR_BROWSER_SOCKET": "/tmp/b.invalid"}),
            patch.object(solver_transport, "_push_hostname_shorthands"),
            patch.object(
                solver_transport, "_browser_hostnames_pushed", {"source.invalid": "XX"}
            ),
            patch.object(solver_transport, "warn", self.warn),
            patch("quasarr.i18n._catalog", lambda: {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = MagicMock()
        self.state.values = {
            "user_agent": "UA/1.0",
            "config": lambda _section: {"xx": "source.invalid"},
        }

    def test_every_browser_call_reports_busy_and_names_the_site(self):
        session = requests.Session()
        for call in (
            lambda: cloudflare.browser_solver_get(self.state, PAGE),
            lambda: cloudflare.browser_solver_post(self.state, PAGE),
            lambda: cloudflare.update_session_via_browser_solver(
                MagicMock(), self.state, session, PAGE
            ),
        ):
            self.warn.reset_mock()
            with self.assertRaises(BrowserBusyError):
                call()
            self.warn.assert_called_once_with(
                "The browser is busy, so a request to XX was skipped. Try again in a moment."
            )

    def test_browser_command_failure_reports_the_runtime_message(self):
        response = requests.Response()
        response.status_code = 500
        response.url = URL
        response._content = (
            b'{"status":"error","message":"Error: Error solving the challenge. '
            b'Timeout after 30.0 seconds."}'
        )
        with patch("quasarr_local_ipc.request", return_value=response):
            for command in (
                cloudflare.browser_solver_get,
                cloudflare.browser_solver_post,
            ):
                with self.subTest(command=command.__name__):
                    with self.assertRaisesRegex(
                        cloudflare.BrowserSolverError,
                        r"^Browser error: Error: Error solving the challenge\. Timeout after 30\.0 seconds\.$",
                    ):
                        command(self.state, PAGE)

    def test_unstructured_browser_error_reports_only_the_status(self):
        response = requests.Response()
        response.status_code = 500
        response.url = URL
        response._content = b"Invalid response body"
        with (
            patch("quasarr_local_ipc.request", return_value=response),
            self.assertRaisesRegex(
                cloudflare.BrowserSolverError, r"^Browser error: HTTP 500$"
            ),
        ):
            cloudflare.browser_solver_get(self.state, PAGE)

    def test_browser_connection_failure_still_reports_unreachable(self):
        with (
            patch(
                "quasarr_local_ipc.request",
                side_effect=requests.ConnectionError("Local IPC request failed"),
            ),
            self.assertRaisesRegex(
                cloudflare.BrowserSolverError,
                r"^Could not reach the browser: Local IPC request failed$",
            ),
        ):
            cloudflare.browser_solver_get(self.state, PAGE)

    def test_a_refused_session_needs_no_cleanup(self):
        with (
            patch.object(cloudflare, "_schedule_session_cleanup") as cleanup,
            self.assertRaises(BrowserBusyError),
        ):
            cloudflare.browser_solver_create_session(self.state)
        cleanup.assert_not_called()

    def test_the_site_is_not_blamed(self):
        with patch.object(hostname_issues, "_get_db") as database:
            hostname_issues.mark_hostname_issue("xx", "search", BrowserBusyError())
        database.assert_not_called()

    def test_a_page_joins_the_queue_only_once(self):
        challenge = custom_source.FetchResult(None, "blocked", 403, blocked=True)
        with patch.object(
            custom_source, "_fetch_once", return_value=challenge
        ) as fetch:
            result = custom_source.fetch_markup(self.state, PAGE, 15, True)
        self.assertIsInstance(result.issue, BrowserBusyError)
        self.assertEqual(["request.get"], self.commands)
        fetch.assert_called_once()

    def grab(self, get_links):
        source = SimpleNamespace(get_download_links=get_links)
        with (
            patch(
                "quasarr.downloads.get_download_sources", return_value={"xx": source}
            ),
            patch("quasarr.downloads.get_download_category_mirrors", return_value=[]),
            patch("quasarr.downloads.package_id_exists", return_value=False),
            patch("quasarr.downloads.mark_hostname_issue"),
            patch(
                "quasarr.downloads.generate_deterministic_package_id",
                return_value="synthetic-package-id",
            ),
            patch("quasarr.downloads.fail") as fail,
        ):
            fail.return_value = {"success": True, "failed": True}
            result = download(
                self.state, "Radarr/7", "movies", "T", PAGE, 1, "", None, "xx"
            )
        return result, fail

    def test_a_grab_is_not_stored_as_failed(self):
        def swallowed(*_):
            try:
                cloudflare.browser_solver_get(self.state, PAGE)
            except RuntimeError:
                return {"links": []}

        def raised(*_):
            cloudflare.browser_solver_get(self.state, PAGE)

        for get_links in (swallowed, raised):
            with self.subTest(get_links.__name__):
                result, fail = self.grab(get_links)
                fail.assert_not_called()
                self.assertTrue(result["transient"])
                self.assertTrue(result["browser_busy"])
                self.assertIsNone(result["package_id"])
                self.assertIn("busy", result["reason"])

        # the next release without links is a real failure again
        result, fail = self.grab(lambda *_: {"links": []})
        fail.assert_called_once()
        self.assertNotIn("transient", result)

    def test_an_incomplete_search_is_not_cached(self):
        def busy():
            try:
                cloudflare.browser_solver_get(self.state, PAGE)
            except RuntimeError:
                return []

        for run, cached in ((busy, False), (list, True)):
            with patch.object(search.search_cache, "set") as cache:
                future = Future()
                search._run_source_search(run, future, ("key", 300), time.time())
            self.assertEqual([], future.result())
            self.assertEqual(cached, cache.called)

    def test_a_search_nobody_waits_for_stops_using_the_browser(self):
        def run():
            session = cloudflare.LazyBrowserSolverSession(self.state)
            session.session_id = "open"
            try:
                cloudflare.browser_solver_get(self.state, PAGE)
            except RuntimeError:
                return []
            finally:
                session.close()

        grace = search.SEARCH_BROWSER_GRACE_SECONDS
        for deadline, commands in (
            # a late result still fills the cache for the next search
            (time.time() - grace / 2, ["request.get", "sessions.destroy"]),
            (time.time() - grace - 1, ["sessions.destroy"]),
        ):
            self.commands.clear()
            future = Future()
            with (
                patch.object(search.search_cache, "set") as cache,
                patch.object(cloudflare, "_schedule_session_cleanup"),
            ):
                search._run_source_search(run, future, ("key", 300), deadline)
            self.assertEqual([], future.result())
            self.assertEqual(commands, self.commands)
            cache.assert_not_called()

        # the limit ends with the search
        self.commands.clear()
        with self.assertRaises(BrowserBusyError):
            cloudflare.browser_solver_get(self.state, PAGE)
        self.assertEqual(["request.get"], self.commands)


if __name__ == "__main__":
    unittest.main()
