"""Backend rollout, candidate validation and startup behavior."""

import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import requests
from bottle import Bottle

from quasarr.downloads.backends import haul, lifecycle, submission_ready, submit
from quasarr.downloads.backends.config import (
    downloader_configured,
    haul_config,
    jd_enabled,
    migrate_downloader_selection,
    selected_backend,
)
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.packages import delete_package
from quasarr.providers import auth, shared_state, web_server
from quasarr.storage.config import Config
from quasarr.storage.setup.downloader import (
    downloader_config,
    downloader_status,
    save_downloader_settings,
)


class DownloaderSetupTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.values = {
            "configfile": str(directory / "Quasarr.ini"),
            "dbfile": str(directory / "Quasarr.db"),
            "external_address": "http://quasarr.invalid",
        }
        self.enterContext(patch.object(shared_state, "values", self.values))
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        self.enterContext(patch.object(auth, "_AUTH_PASS", ""))
        self.validate = self.enterContext(
            patch("quasarr.downloads.backends.haul.validate_config")
        )
        self.validate.return_value = {
            "configured": True,
            "reachable": True,
            "ready": True,
            "reason": "",
            "done_dir": "/downloads",
        }
        self.app = Bottle()
        self.app.catchall = False
        self.app.post(
            "/settings", callback=lambda: save_downloader_settings(shared_state)
        )
        self.app.get("/status", callback=lambda: downloader_status(shared_state))
        self.candidate = {
            "backend": "haul",
            "url": "https://haul.invalid/",
            "token": "synthetic-haul-token",
            "import_root": "/mnt/downloads",
        }

    def jobs(self, name):
        return patch.multiple(
            f"quasarr.downloads.backends.{name}",
            has_jobs=lambda _: True,
            holds_server=lambda _: True,
        )

    def request(self, path, body=None, *, form=False, app=None):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO=path)
        env["quasarr.setup"] = True
        if body is not None:
            payload = (urlencode(body) if form else json.dumps(body)).encode()
            env.update(
                REQUEST_METHOD="POST",
                CONTENT_TYPE=(
                    "application/x-www-form-urlencoded" if form else "application/json"
                ),
                CONTENT_LENGTH=str(len(payload)),
            )
            env["wsgi.input"] = io.BytesIO(payload)
        statuses = []
        response = b"".join(
            (app or self.app)(
                env, lambda status, *_: statuses.append(int(status.split()[0]))
            )
        )
        return statuses[0], response

    def test_existing_jd_installation_is_migrated_once_without_setup(self):
        Config("JDownloader").save_many(
            {"user": "user@example.invalid", "password": "test", "device": "Device"}
        )
        self.assertIsNone(selected_backend(shared_state))
        self.assertTrue(migrate_downloader_selection(shared_state))
        self.assertEqual(selected_backend(shared_state), "jdownloader")
        self.assertTrue(downloader_configured(shared_state))
        self.assertEqual(Config("JDownloader").get("password"), "test")
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        self.assertFalse(migrate_downloader_selection(shared_state))
        self.assertEqual(selected_backend(shared_state), "haul")

    def test_new_installation_has_no_downloader_until_one_is_chosen(self):
        self.assertFalse(migrate_downloader_selection(shared_state))
        self.assertIsNone(selected_backend(shared_state))
        self.assertFalse(downloader_configured(shared_state))
        self.assertFalse(jd_enabled(shared_state))
        self.assertFalse(submission_ready(shared_state))
        request = DownloadRequest("Quasarr_test", "Example", ("https://a.invalid/x",))
        self.assertEqual(submit(shared_state, request).status, "unavailable")

    def test_haul_is_selectable_directly_in_settings(self):
        status, body = self.request("/settings", self.candidate)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["backend"], "haul")
        self.assertEqual(selected_backend(shared_state), "haul")
        self.assertFalse(jd_enabled(shared_state))

    def test_invalid_candidate_keeps_selection(self):
        self.validate.return_value.update(
            ready=False, reason="Haul rejected the API token."
        )
        status, body = self.request("/settings", self.candidate)
        self.assertEqual(status, 400)
        self.assertEqual(
            json.loads(body)["health"]["reason"], "Haul rejected the API token."
        )
        self.assertIsNone(selected_backend(shared_state))
        self.assertNotIn(self.candidate["token"].encode(), body)

    def test_haul_first_run_finishes_without_jd_and_keeps_token_secret(self):
        with (
            patch.object(web_server, "serve_setup", side_effect=lambda app: app),
            patch.object(web_server, "finish_setup_step") as finish,
            patch.object(shared_state, "set_device") as connect_jd,
        ):
            app = downloader_config(shared_state)
            self.assertIn(b"/haul", self.request("/", app=app)[1])
            self.assertIn(b'name="token"', self.request("/haul", app=app)[1])
            status, body = self.request(
                "/api/setup/downloader", self.candidate, form=True, app=app
            )
        self.assertEqual(status, 200)
        finish.assert_called_once()
        connect_jd.assert_not_called()
        self.assertEqual(selected_backend(shared_state), "haul")
        self.assertTrue(downloader_configured(shared_state))
        self.assertFalse(jd_enabled(shared_state))
        self.assertEqual(haul_config(shared_state)["token"], self.candidate["token"])
        self.assertEqual(
            haul_config(shared_state)["url"], self.candidate["url"].rstrip("/")
        )
        self.assertNotIn(self.candidate["token"].encode(), body)
        self.assertNotIn(
            self.candidate["token"].encode(),
            Path(self.values["configfile"]).read_bytes(),
        )
        _, status_body = self.request("/status")
        self.assertEqual(set(json.loads(status_body)["backends"]), {"haul"})
        self.assertNotIn(self.candidate["token"].encode(), status_body)

    def test_switch_keeps_owned_connection_and_allows_token_rotation(self):
        Config("JDownloader").save_many(
            {"user": "user@example.invalid", "password": "test", "device": "Device"}
        )
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        self.assertTrue(jd_enabled(shared_state))
        with patch.object(shared_state, "set_device", return_value=True):
            self.assertEqual(
                self.request("/settings", {"backend": "jdownloader"})[0], 200
            )
        self.assertEqual(selected_backend(shared_state), "jdownloader")
        with self.jobs("haul"):
            changed = dict(
                self.candidate, url="https://another.invalid", activate=False
            )
            self.assertEqual(self.request("/settings", changed)[0], 409)
            rotated = dict(self.candidate, token="synthetic-new-token", activate=False)
            self.assertEqual(self.request("/settings", rotated)[0], 200)
            _, body = self.request("/status")
        self.assertEqual(set(json.loads(body)["backends"]), {"jdownloader", "haul"})
        self.assertEqual(haul_config(shared_state)["token"], "synthetic-new-token")
        self.assertEqual(selected_backend(shared_state), "jdownloader")

    def test_removed_jobs_of_a_dead_server_do_not_block_a_new_address(self):
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        config = haul_config(shared_state)
        for package_id in ("Quasarr_a", "Quasarr_b"):
            haul.haul_store.claim(
                shared_state,
                package_id,
                package_id,
                (config["url"], config["done_dir"], config["import_root"]),
                haul.new_job_folder("Quasarr/", package_id),
            )
        moved = dict(self.candidate, url="https://another.invalid")
        with (
            patch.object(haul, "CLAIM_TIMEOUT", 0),
            patch(
                "quasarr.downloads.backends.haul_http.requests.request",
                side_effect=requests.ConnectionError,
            ),
        ):
            self.assertEqual(self.request("/settings", moved)[0], 409)
            self.assertFalse(delete_package(shared_state, "Quasarr_a"))
            # The other job still needs the old server.
            self.assertEqual(self.request("/settings", moved)[0], 409)
            self.assertFalse(delete_package(shared_state, "Quasarr_b"))
        rotated = dict(self.candidate, token="synthetic-new-token")
        self.assertEqual(self.request("/settings", rotated)[0], 200)
        self.assertTrue(haul.has_jobs(shared_state))
        self.assertEqual(self.request("/settings", moved)[0], 200)
        self.assertFalse(haul.has_jobs(shared_state))

    def test_endpoint_change_never_sends_the_saved_token(self):
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        self.validate.reset_mock()
        changed = dict(self.candidate, url="https://another.invalid", token="")
        self.assertEqual(self.request("/settings", changed)[0], 400)
        self.validate.assert_not_called()
        changed["token"] = "synthetic-new-token"
        with self.jobs("haul"):
            self.assertEqual(self.request("/settings", changed)[0], 409)
        self.validate.assert_not_called()
        self.assertEqual(
            haul_config(shared_state)["url"], self.candidate["url"].rstrip("/")
        )

    def test_haul_worker_reports_root_mismatch_without_jd_work(self):
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        self.validate.return_value["done_dir"] = "/another"
        with (
            patch.object(lifecycle, "configure_error_log"),
            patch.object(
                lifecycle, "time", Mock(sleep=Mock(side_effect=KeyboardInterrupt))
            ),
            patch.object(
                lifecycle.jd_connection, "set_device_from_config"
            ) as connect_jd,
        ):
            lifecycle.haul_connection(self.values, shared_state.lock)
            lifecycle.jdownloader_connection(self.values, shared_state.lock)
        connect_jd.assert_not_called()
        self.assertFalse(lifecycle.haul_health(shared_state)["ready"])
        self.assertTrue(lifecycle.haul_health(shared_state)["reachable"])
