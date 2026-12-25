import threading
import unittest

from quasarr.providers import shared_state


class ConnectionInfoNormalizationTests(unittest.TestCase):
    def setUp(self):
        self._prev_values = shared_state.values
        self._prev_lock = shared_state.lock
        shared_state.set_state({}, threading.Lock())

    def tearDown(self):
        shared_state.set_state(self._prev_values, self._prev_lock)

    def test_strips_trailing_slashes_from_external_and_internal_addresses(self):
        shared_state.set_connection_info(
            "http://quasarr.invalid:8080/",
            "https://quasarr.invalid/",
            8080,
        )
        self.assertEqual(
            "http://quasarr.invalid:8080", shared_state.values["internal_address"]
        )
        self.assertEqual(
            "https://quasarr.invalid", shared_state.values["external_address"]
        )
        self.assertEqual(
            "https://quasarr.invalid/captcha",
            f"{shared_state.values['external_address']}/captcha",
        )

    def test_appends_port_after_stripping_trailing_slash_on_internal_address(self):
        shared_state.set_connection_info(
            "http://quasarr.invalid///",
            "https://quasarr.invalid/subpath/",
            8080,
        )
        self.assertEqual(
            "http://quasarr.invalid:8080", shared_state.values["internal_address"]
        )
        self.assertEqual(
            "https://quasarr.invalid/subpath", shared_state.values["external_address"]
        )

    def test_preserves_addresses_without_trailing_slashes(self):
        shared_state.set_connection_info(
            "http://127.0.0.1:8080",
            "https://quasarr.invalid",
            8080,
        )
        self.assertEqual(
            "http://127.0.0.1:8080", shared_state.values["internal_address"]
        )
        self.assertEqual(
            "https://quasarr.invalid", shared_state.values["external_address"]
        )
        self.assertEqual(8080, shared_state.values["port"])


if __name__ == "__main__":
    unittest.main()
