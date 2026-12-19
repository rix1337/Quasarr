# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch
from wsgiref.util import setup_testing_defaults

from bottle import Bottle

from quasarr.api.arr import setup_arr_routes
from quasarr.downloads.packages import delete_package


class PackageDeleteTests(unittest.TestCase):
    def _shared_state(self):
        shared_state = MagicMock()
        shared_state.get_device.return_value = MagicMock()
        return shared_state

    def test_missing_package_delete_fails_by_default(self):
        shared_state = self._shared_state()

        with (
            patch(
                "quasarr.downloads.packages.JDPackageCache",
                return_value=MagicMock(stale=False),
            ) as cache_cls,
            patch(
                "quasarr.downloads.packages.get_packages",
                return_value={"queue": [], "history": []},
            ) as get_packages,
        ):
            deleted = delete_package(
                shared_state,
                "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef",
            )

        self.assertFalse(deleted)
        cache_cls.assert_called_once_with(
            shared_state.get_device.return_value, last_known=False
        )
        get_packages.assert_called_once_with(
            shared_state, _cache=cache_cls.return_value, auto_start=False
        )

    def test_given_device_is_used_instead_of_waiting_for_a_reconnect(self):
        shared_state = self._shared_state()
        device = MagicMock()

        with (
            patch(
                "quasarr.downloads.packages.JDPackageCache",
                return_value=MagicMock(stale=False),
            ) as cache_cls,
            patch(
                "quasarr.downloads.packages.get_packages",
                return_value={"queue": [], "history": []},
            ),
        ):
            delete_package(
                shared_state,
                "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef",
                device=device,
            )

        cache_cls.assert_called_once_with(device, last_known=True)
        shared_state.get_device.assert_not_called()

    def test_unreadable_jdownloader_fails_a_native_delete(self):
        shared_state = self._shared_state()

        with (
            patch(
                "quasarr.downloads.packages.JDPackageCache",
                return_value=MagicMock(stale=True),
            ),
            patch(
                "quasarr.downloads.packages.get_packages",
                return_value={"queue": [], "history": []},
            ),
        ):
            deleted = delete_package(
                shared_state,
                "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef",
                missing_ok=True,
                device=MagicMock(),
            )

        self.assertFalse(deleted)

    def test_missing_package_delete_can_be_idempotent_for_arr_clients(self):
        shared_state = self._shared_state()

        with (
            patch("quasarr.downloads.packages.JDPackageCache"),
            patch(
                "quasarr.downloads.packages.get_packages",
                return_value={"queue": [], "history": []},
            ),
        ):
            deleted = delete_package(
                shared_state,
                "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef",
                missing_ok=True,
            )

        self.assertTrue(deleted)

    def test_arr_delete_endpoint_treats_missing_package_as_complete(self):
        app = Bottle()
        setup_arr_routes(app)
        package_id = "Quasarr_tv_deadbeefdeadbeefdeadbeefdeadbeef"

        with patch("quasarr.api.arr.delete_package", return_value=True) as delete:
            status, payload = self._call_app(
                app,
                f"mode=queue&name=delete&value={package_id}",
            )

        self.assertEqual("200 OK", status)
        self.assertEqual({"status": True, "nzo_ids": [package_id]}, payload)
        _shared_state, called_package_id = delete.call_args.args
        self.assertEqual(package_id, called_package_id)
        self.assertEqual(
            {"package_title": None, "missing_ok": True},
            delete.call_args.kwargs,
        )

    def test_unknown_arr_requests_do_not_log_query_credentials_or_payloads(self):
        app = Bottle()
        setup_arr_routes(app)
        for operation in ("mode=unknown", "t=unknown", "other=unknown"):
            with (
                self.subTest(operation=operation),
                patch("quasarr.api.arr.warn") as warn,
                patch("quasarr.api.arr.info") as info,
            ):
                status, _ = self._call_app(
                    app, operation + "&apikey=sample-secret&payload=sample-private"
                )
                self.assertEqual(status, "200 OK")
                messages = str(warn.call_args_list + info.call_args_list)
                self.assertTrue(warn.called or info.called)
                self.assertNotIn("sample-secret", messages)
                self.assertNotIn("sample-private", messages)

    def _call_app(self, app, query_string):
        environ = {}
        setup_testing_defaults(environ)
        environ.update(
            {
                "REQUEST_METHOD": "GET",
                "PATH_INFO": "/api",
                "QUERY_STRING": query_string,
                "wsgi.input": BytesIO(b""),
            }
        )
        captured = {}

        def start_response(status, headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = headers

        body = b"".join(app(environ, start_response)).decode("utf-8")
        return captured["status"], body if body.startswith("<?xml") else json.loads(
            body
        )


if __name__ == "__main__":
    unittest.main()
