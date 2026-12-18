"""Startup check of the embedded browser, which can start after Quasarr."""

import unittest
from unittest.mock import patch

import quasarr

URL = "unix+json://browser.invalid/command"


class BrowserStartupCheckTests(unittest.TestCase):
    def setUp(self):
        self.sleep = self.enterContext(patch.object(quasarr.time, "sleep"))
        self.clock = self.enterContext(patch.object(quasarr.time, "monotonic"))

    def test_waits_for_a_browser_that_answers_late(self):
        self.clock.side_effect = [0, 1, 2]
        with patch.object(
            quasarr, "check_browser_solver", side_effect=[False, False, "1.0.0"]
        ) as check:
            self.assertTrue(quasarr.wait_for_browser_solver(URL, timeout=30))
        self.assertEqual(3, check.call_count)
        self.assertEqual(2, self.sleep.call_count)

    def test_gives_up_on_a_missing_browser_after_the_timeout(self):
        self.clock.side_effect = [0, 10, 20, 30]
        with patch.object(quasarr, "check_browser_solver", return_value=False) as check:
            self.assertFalse(quasarr.wait_for_browser_solver(URL, timeout=30))
        self.assertEqual(3, check.call_count)

    def test_warns_only_when_the_browser_never_answers(self):
        state = {"configfile": "/config.invalid/Quasarr.ini"}
        for ready, warnings in ((True, 0), (False, 1)):
            with (
                self.subTest(ready=ready),
                patch.object(quasarr.shared_state, "set_state"),
                patch.object(quasarr.shared_state, "values", state),
                patch.object(quasarr, "configure_error_log"),
                patch.object(quasarr, "embedded_solver_url", return_value=URL),
                patch.object(quasarr, "wait_for_browser_solver", return_value=ready),
                patch.object(quasarr, "warn") as warn,
            ):
                quasarr.browser_solver_checker({}, None)
            self.assertEqual(warnings, warn.call_count)


if __name__ == "__main__":
    unittest.main()
