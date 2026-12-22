# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import threading
import unittest
from unittest import mock

from quasarr.downloads.backends import jd_connection
from quasarr.providers import shared_state
from quasarr.providers.myjd_api import MYJDException


class ReconnectFailFastTests(unittest.TestCase):
    def test_lost_connection_raises_instead_of_waiting(self):
        with (
            mock.patch.object(shared_state, "values", {"device": object()}),
            mock.patch.object(jd_connection, "check_device", return_value=False),
            mock.patch.object(shared_state, "update"),
            mock.patch.object(jd_connection.time, "sleep") as sleep,
        ):
            with shared_state.reconnect_without_waiting():
                with self.assertRaises(MYJDException):
                    shared_state.get_device()
        sleep.assert_not_called()

    def test_a_request_that_gives_up_counts_as_lost(self):
        def failing(device):
            raise MYJDException("timeout")

        with (
            mock.patch.object(jd_connection, "get_device", return_value=object()),
            mock.patch.object(jd_connection, "connect_device", return_value=False),
            mock.patch.object(shared_state, "update"),
        ):
            with shared_state.reconnect_without_waiting():
                self.assertFalse(shared_state.connection_lost())
                shared_state.run_device_request("synthetic", failing, default=False)
                self.assertTrue(shared_state.connection_lost())
        self.assertFalse(shared_state.connection_lost())

    def test_a_request_the_transport_could_not_send_counts_as_lost(self):
        with mock.patch.object(jd_connection, "get_device", return_value=object()):
            self.assertFalse(
                shared_state.run_device_request("synthetic", lambda _d: False)
            )
            self.assertFalse(shared_state.connection_lost())
            with shared_state.reconnect_without_waiting():
                shared_state.run_device_request("synthetic", lambda _d: False)
                self.assertTrue(shared_state.connection_lost())

    def test_other_threads_keep_waiting_for_the_reconnect(self):
        seen = {}

        def other_thread():
            seen["fail_fast"] = getattr(jd_connection._reconnect, "fail_fast", False)

        with shared_state.reconnect_without_waiting():
            thread = threading.Thread(target=other_thread)
            thread.start()
            thread.join()
        self.assertEqual({"fail_fast": False}, seen)
        self.assertFalse(getattr(jd_connection._reconnect, "fail_fast", False))


if __name__ == "__main__":
    unittest.main()
