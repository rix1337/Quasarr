# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import base64
import json
import unittest
from unittest import mock

import requests
from Cryptodome.Cipher import AES

from quasarr.providers import myjd_api
from quasarr.providers.myjd_api import Jddevice, Myjdapi

KEY = b"0" * 32
RELAY = "https://relay.invalid"
ADDRESS = {"ip": "192.0.2.1", "port": 3129}
OTHER_ADDRESS = {"ip": "192.0.2.2", "port": 3129}
INFOS = "/device/getDirectConnectionInfos"


def _answer(rid, data):
    body = json.dumps({"rid": rid, "data": data}).encode()
    body += bytes([16 - len(body) % 16]) * (16 - len(body) % 16)
    encrypted = AES.new(KEY[16:], AES.MODE_CBC, KEY[:16]).encrypt(body)
    return mock.Mock(status_code=200, text=base64.b64encode(encrypted).decode())


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.api = Myjdapi()
        for name, value in {
            "api_url": RELAY,
            "login_secret": KEY,
            "device_encryption_token": KEY,
            "session_token": "synthetic",
            "connected": True,
        }.items():
            setattr(self.api, f"_Myjdapi__{name}", value)
        self.infos = [ADDRESS]
        self.failures = {}
        self.sent = []
        patcher = mock.patch.object(myjd_api.requests, "post", side_effect=self._post)
        self.post = patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, url, **kwargs):
        route = "relay" if url.startswith(RELAY) else url.split("/")[2].split(":")[0]
        path = "/" + url.split("/", 4)[4]
        self.sent.append((route, path))
        if path != INFOS and route in self.failures:
            raise self.failures[route]
        data = {"infos": list(self.infos)} if path == INFOS else "RUNNING"
        return _answer(self.api._Myjdapi__request_id, data)

    def device(self):
        device = Jddevice(self.api, {"name": "JD", "id": "d1", "type": "jd"})
        self.sent.clear()
        return device

    def test_a_failed_request_is_sent_once_and_always_verified(self):
        for error in (
            requests.exceptions.ReadTimeout,
            requests.exceptions.ConnectTimeout,
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ConnectionError,
            requests.exceptions.SSLError,
        ):
            for method in ("GET", "POST"):
                with (
                    self.subTest(error=error.__name__, method=method),
                    mock.patch.object(
                        myjd_api.requests, method.lower(), side_effect=error
                    ) as send,
                ):
                    self.assertIsNone(self.api.request_api("/synthetic", method))
                    send.assert_called_once()
                    self.assertNotIn("verify", send.call_args.kwargs)

    def test_add_links_is_sent_once_per_route(self):
        device = self.device()
        timeout = requests.exceptions.ReadTimeout()
        self.failures = {ADDRESS["ip"]: timeout, "relay": timeout}
        self.assertFalse(device.linkgrabber.add_links())
        self.assertEqual(
            [
                (ADDRESS["ip"], "/linkgrabberv2/addLinks"),
                ("relay", "/linkgrabberv2/addLinks"),
            ],
            self.sent,
        )

    def test_a_failed_direct_connection_falls_back_and_cools_down(self):
        for error in (
            requests.exceptions.ReadTimeout(),
            requests.exceptions.ConnectionError(),
            requests.exceptions.ChunkedEncodingError(),
        ):
            with self.subTest(error=type(error).__name__):
                device = self.device()
                self.failures = {ADDRESS["ip"]: error}
                state = device.downloadcontroller.get_current_state
                self.assertEqual("RUNNING", state())
                self.assertEqual("RUNNING", state())
                self.assertEqual(
                    [ADDRESS["ip"], "relay", "relay"],
                    [route for route, path in self.sent if path != INFOS],
                )

    def test_a_changed_address_replaces_the_old_one(self):
        device = self.device()
        self.failures = {ADDRESS["ip"]: requests.exceptions.ConnectionError()}
        self.infos = [OTHER_ADDRESS]
        state = device.downloadcontroller.get_current_state
        self.assertEqual("RUNNING", state())
        with mock.patch.object(device, "_Jddevice__direct_connection_cooldown", 0):
            self.sent.clear()
            self.assertEqual("RUNNING", state())
        self.assertEqual([OTHER_ADDRESS["ip"]], [route for route, _ in self.sent])


if __name__ == "__main__":
    unittest.main()
