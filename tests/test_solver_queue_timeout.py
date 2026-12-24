"""Waiting for a browser slot does not eat into the time a solve gets."""

import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from quasarr.constants import (
    BROWSER_SOLVER_QUEUE_SECONDS,
    SESSION_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.providers import cloudflare, solver_transport
from quasarr.search.sources.helpers import custom_source

URL = "unix+json://%2Ftmp%2Fbrowser.invalid.sock/command"


class SolverQueueTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        ipc = types.ModuleType("quasarr_local_ipc")
        ipc.request = lambda method, url, **kwargs: (
            self.calls.append(kwargs) or SimpleNamespace(status_code=200)
        )
        for patcher in (
            patch.dict(sys.modules, {"quasarr_local_ipc": ipc}),
            patch.object(solver_transport, "_push_hostname_shorthands"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_browser_commands_get_extra_time_to_queue(self):
        for cmd in ("request.get", "request.post", "sessions.create"):
            with self.subTest(cmd=cmd):
                self.calls.clear()
                payload = {"cmd": cmd, "maxTimeout": 15000}
                solver_transport.solver_request(URL, json=payload, timeout=25)
                (call,) = self.calls
                self.assertEqual(25 + BROWSER_SOLVER_QUEUE_SECONDS, call["timeout"])
                self.assertEqual(
                    {**payload, "queueTimeout": BROWSER_SOLVER_QUEUE_SECONDS * 1000},
                    call["json"],
                )
                # the caller's own payload stays as it was
                self.assertNotIn("queueTimeout", payload)

    def test_other_requests_keep_their_timeout(self):
        payload = {"cmd": "sessions.destroy", "session": "x"}
        solver_transport.solver_request(URL, json=payload, timeout=5)
        solver_transport.solver_request(URL, method="get", timeout=5)
        self.assertEqual([{"json": payload, "timeout": 5}, {"timeout": 5}], self.calls)

    def test_a_short_search_budget_never_shortens_a_solve(self):
        url = "https://source.invalid/"
        response = SimpleNamespace(status_code=200, text="<html></html>")
        for budget, expected in (
            (15, SESSION_REQUEST_TIMEOUT_SECONDS),
            (90, 90),
        ):
            with (
                self.subTest(budget=budget),
                patch.object(
                    cloudflare, "browser_solver_get", return_value=response
                ) as get,
                patch.object(
                    cloudflare, "browser_solver_post", return_value=response
                ) as post,
                patch.object(
                    cloudflare, "update_session_via_browser_solver", return_value=False
                ) as refresh,
            ):
                custom_source._fetch_once(None, url, budget, True)
                custom_source._fetch_once(None, url, budget, True, data={"q": "x"})
                custom_source._refresh_clearance(
                    None, custom_source._HostSession(), url, budget
                )
                for call in (get, post, refresh):
                    self.assertEqual(expected, call.call_args.kwargs["timeout"])


if __name__ == "__main__":
    unittest.main()
