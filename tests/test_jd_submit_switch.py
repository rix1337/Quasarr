"""A submission must not reach JDownloader after the user switched away from it."""

import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from quasarr.downloads.backends import jd_connection
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.providers import shared_state
from quasarr.providers.myjd_api import RequestTimeoutException
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

REQUEST = DownloadRequest(
    "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef",
    "Sample.Release",
    ("https://mirror-a.invalid/file",),
    "",
    "",
)


class SubmitSwitchTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.add_links = self.device.linkgrabber.add_links
        self.add_links.return_value = {"id": 1}
        self.enterContext(
            patch.object(
                shared_state,
                "values",
                {"database": DataBase, "config": Config, "device": self.device},
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Config("Downloader")
        self.config.save("backend", "jdownloader")

        self.now = 0.0
        self.on_sleep = lambda: None
        clock = self.enterContext(patch.object(jd_connection, "time"))
        clock.monotonic.side_effect = lambda: self.now
        clock.sleep.side_effect = self.sleep
        # A connected device is the mock itself, anything else is offline.
        self.enterContext(
            patch.object(
                jd_connection, "check_device", side_effect=lambda d: d is self.device
            )
        )
        self.connect = self.enterContext(
            patch.object(jd_connection, "connect_device", side_effect=self.reconnect)
        )
        self.online = True

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep()

    def reconnect(self):
        if self.online:
            shared_state.update("device", self.device)
        return self.online

    def switch(self):
        self.config.save("backend", "haul")

    def submit(self):
        return JDownloaderBackend(shared_state).submit(REQUEST).status

    def test_selected_jdownloader_gets_the_links_once(self):
        self.assertEqual("accepted", self.submit())
        self.add_links.assert_called_once()
        self.connect.assert_not_called()

    def test_submission_waits_until_jdownloader_is_back(self):
        shared_state.update("device", False)
        self.online = False

        def back():
            # Past the tenth failure, so the one minute interval is covered too.
            self.online = self.now >= 90

        self.on_sleep = back
        self.assertEqual("accepted", self.submit())
        self.assertEqual(90, self.now)
        self.assertEqual(12, self.connect.call_count)
        self.add_links.assert_called_once()

    def test_switch_ends_a_long_reconnect_wait(self):
        shared_state.update("device", False)
        self.online = False

        def switch_later():
            # In the middle of the first one minute interval
            if self.now >= 36:
                self.switch()

        self.on_sleep = switch_later
        self.assertEqual("unavailable", self.submit())
        self.assertEqual(36, self.now)
        self.assertEqual(11, self.connect.call_count)
        self.add_links.assert_not_called()

    def test_switch_during_the_reconnect_itself_sends_nothing(self):
        shared_state.update("device", False)

        def reconnect():
            self.switch()
            return self.reconnect()

        self.connect.side_effect = reconnect
        self.assertEqual("unavailable", self.submit())
        self.add_links.assert_not_called()

    def test_switch_during_the_first_attempt_stops_the_retry(self):
        def fail(**_):
            self.switch()
            raise RequestTimeoutException("fixture")

        self.add_links.side_effect = fail
        self.assertEqual("unavailable", self.submit())
        self.add_links.assert_called_once()
        self.connect.assert_not_called()

    def test_switch_during_the_retry_reconnect_sends_nothing_more(self):
        self.add_links.side_effect = RequestTimeoutException("fixture")

        def reconnect():
            self.switch()
            return self.reconnect()

        self.connect.side_effect = reconnect
        self.assertEqual("unavailable", self.submit())
        self.add_links.assert_called_once()

    def test_retry_still_runs_while_jdownloader_stays_selected(self):
        self.add_links.side_effect = [RequestTimeoutException("fixture"), {"id": 1}]
        self.assertEqual("accepted", self.submit())
        self.assertEqual(2, self.add_links.call_count)

    def test_links_already_sent_count_as_accepted_after_a_switch(self):
        def accept(**_):
            self.switch()
            return {"id": 1}

        self.add_links.side_effect = accept
        self.assertEqual("accepted", self.submit())

    def test_no_request_reaches_jdownloader_after_a_switch(self):
        self.switch()
        self.assertIsNone(shared_state.get_device())
        self.assertIsNone(
            shared_state.run_device_request("synthetic", lambda _d: "state")
        )
        self.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
