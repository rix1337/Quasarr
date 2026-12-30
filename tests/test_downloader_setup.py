"""Backend rollout, candidate validation and startup behavior."""

import io
import json
import re
import sqlite3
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
    migrate_downloader_selection,
    pyload_config,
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
from quasarr.storage.setup.hostnames import hostnames_config
from quasarr.storage.setup.jdownloader import save_jdownloader_settings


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
        self.assertFalse(submission_ready(shared_state))
        request = DownloadRequest("Quasarr_test", "Example", ("https://a.invalid/x",))
        self.assertEqual(submit(shared_state, request).status, "unavailable")

    def test_haul_is_selectable_directly_in_settings(self):
        status, body = self.request("/settings", self.candidate)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["backend"], "haul")
        self.assertEqual(selected_backend(shared_state), "haul")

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

    def test_pyload_setup_opens_its_script_without_leaving_the_wizard(self):
        with patch.object(web_server, "serve_setup", side_effect=lambda app: app):
            app = downloader_config(shared_state)
            _, form = self.request("/pyload", app=app)
            link = b'<a href="/help#pyload-delete-script" target="_blank"'
            self.assertIn(link, form)
            self.assertNotIn(link, self.request("/haul", app=app)[1])
            status, page = self.request("/help", app=app)
            self.assertEqual(status, 200)
            self.assertIn(b'id="pyload-delete-script"', page)
            self.assertNotIn(b'id="primary-nav"', page)
            self.assertIn(b'id="pyload-script-copy"', page)
            self.assertIn(b"scripts/package_deleted/quasarr.sh", page)
            self.assertIn(b"/static/help.js", page)
            # Setup serves none of the pages the full guide links to.
            links = set(re.findall(rb'<a [^>]*href="(/[^"]*)"', page))
            self.assertLessEqual(links, {b"/"})
            app.catchall = True
            for path in ("/settings", "/settings/downloader", "/packages", "/sites"):
                self.assertEqual(self.request(path, app=app)[0], 404, path)

    def test_sites_setup_opens_its_help_without_leaving_the_wizard(self):
        with patch.object(web_server, "serve_setup", side_effect=lambda app: app):
            app = hostnames_config(shared_state)
        self.assertIn(b'href="/help#adding-sites"', self.request("/", app=app)[1])
        status, page = self.request("/help", app=app)
        self.assertEqual(status, 200)
        self.assertIn(b'id="adding-sites"', page)
        self.assertNotIn(b'id="primary-nav"', page)
        # Setup serves none of the other pages the full guide links to.
        links = set(re.findall(rb'<a [^>]*href="(/[^"]*)"', page))
        self.assertEqual(links, {b"/"})

    def test_the_editor_can_install_its_userscript_template_during_setup(self):
        with patch.object(web_server, "serve_setup", side_effect=lambda app: app):
            app = hostnames_config(shared_state)
        path = "/captcha/custom.user.js"
        self.assertIn(path.encode(), self.request("/sources/custom", app=app)[1])
        status, script = self.request(path, app=app)
        self.assertEqual(status, 200)
        self.assertIn(b"// ==UserScript==", script)

    def test_help_during_setup_needs_the_login(self):
        with (
            patch.object(web_server, "serve_setup", side_effect=lambda app: app),
            patch.multiple(auth, _AUTH_USER="user", _AUTH_PASS="synthetic"),
        ):
            for kind, denied in (("form", 302), ("basic", 401)):
                with self.subTest(kind=kind), patch.object(auth, "_AUTH_TYPE", kind):
                    app = downloader_config(shared_state)
                    app.catchall = True
                    status, body = self.request("/help", app=app)
                    self.assertEqual(status, denied)
                    self.assertNotIn(b"pyload-delete-script", body)

    def test_failed_setup_can_be_retried_without_echoing_the_key(self):
        reason = "The connection check failed."
        failed = {**self.validate.return_value, "ready": False, "reason": reason}
        with (
            patch.object(web_server, "serve_setup", side_effect=lambda app: app),
            patch.object(web_server, "finish_setup_step") as finish,
            patch(
                "quasarr.downloads.backends.pyload.validate_config", return_value=failed
            ),
        ):
            self.validate.return_value = failed
            app = downloader_config(shared_state)
            for name in ("haul", "pyload"):
                self.assertIn(b"data-retry", self.request(f"/{name}", app=app)[1])
                candidate = {**self.candidate, "backend": name}
                for form in (False, True):
                    with self.subTest(name=name, form=form):
                        status, body = self.request(
                            "/api/setup/downloader", candidate, form=form, app=app
                        )
                        self.assertEqual(status, 400)
                        self.assertNotIn(candidate["token"].encode(), body)
                        self.assertIn(reason.encode(), body)
                        if form:
                            self.assertIn(f'href="/{name}"'.encode(), body)
                        else:
                            self.assertFalse(json.loads(body)["success"])
            finish.assert_not_called()
            self.assertIsNone(selected_backend(shared_state))

            self.validate.return_value = {**failed, "ready": True, "reason": ""}
            status, body = self.request(
                "/api/setup/downloader", self.candidate, app=app
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"success": True, "backend": "haul"})
            finish.assert_called_once()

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

    def test_only_the_selected_downloader_stays_connected(self):
        jd = {"user": "user@example.invalid", "password": "test", "device": "Device"}
        Config("JDownloader").save_many(jd)
        device = object()
        shared_state.update("device", device)
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        self.assertFalse(shared_state.values["device"])
        _, body = self.request("/status")
        self.assertEqual(set(json.loads(body)["backends"]), {"haul"})

        # Changing the saved account does not connect it for good either.
        self.app.post(
            "/jdownloader", callback=lambda: save_jdownloader_settings(shared_state)
        )

        def connect(*_):
            shared_state.update("device", device)
            return True

        account = {"user": jd["user"], "pass": "new", "device": "Device"}
        with patch.object(shared_state, "set_device", connect):
            self.assertEqual(self.request("/jdownloader", account)[0], 200)
            self.assertFalse(shared_state.values["device"])
            self.assertEqual(Config("JDownloader").get("password"), "new")

            self.assertEqual(
                self.request("/settings", {"backend": "jdownloader"})[0], 200
            )
        self.assertIs(device, shared_state.values["device"])
        with self.jobs("haul"):
            _, body = self.request("/status")
        self.assertEqual(set(json.loads(body)["backends"]), {"jdownloader"})
        rotated = dict(self.candidate, token="synthetic-new-token", activate=False)
        self.assertEqual(self.request("/settings", rotated)[0], 200)
        self.assertFalse(self.validate.call_args.kwargs["configure"])
        self.assertIs(device, shared_state.values["device"])
        self.assertEqual(haul_config(shared_state)["token"], "synthetic-new-token")

    def test_old_jobs_of_an_unselected_server_do_not_block_a_new_address(self):
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        config = haul_config(shared_state)
        instance = (config["url"], config["done_dir"])
        haul.haul_store.claim(shared_state, "Quasarr_a", "A", instance, "Quasarr/A")
        moved = dict(self.candidate, url="https://another.invalid")
        self.assertEqual(self.request("/settings", moved)[0], 409)
        Config("Downloader").save("backend", "jdownloader")
        self.assertEqual(self.request("/settings", moved)[0], 200)
        self.assertEqual(haul_config(shared_state)["url"], moved["url"])
        self.assertEqual([], haul.jobs(shared_state))

    def test_jdownloader_worker_lets_go_once_another_downloader_is_selected(self):
        config = Config("Downloader")
        device = Mock()
        for when in ("connected", "reconnecting"):
            with self.subTest(when):
                config.save("backend", "jdownloader")
                naps = []

                def connect(when=when):
                    if when == "connected":
                        shared_state.update("device", device)
                    return when == "connected"

                def sleep(seconds, naps=naps):
                    naps.append(seconds)
                    config.save("backend", "haul")
                    if len(naps) == 3:
                        raise KeyboardInterrupt

                clock = Mock(sleep=sleep, monotonic=Mock(return_value=0))
                connection = lifecycle.jd_connection
                with (
                    patch.object(lifecycle, "configure_error_log"),
                    patch.object(lifecycle, "time", clock),
                    patch.object(lifecycle, "_maintain_jd") as maintain,
                    patch.object(connection, "time", clock),
                    patch.object(connection, "set_device_from_config", connect),
                    patch.object(connection, "connect_device", return_value=False),
                    patch.object(
                        connection, "check_device", side_effect=lambda d: d is device
                    ),
                    patch.object(lifecycle, "warn") as warn,
                ):
                    lifecycle.jdownloader_connection(self.values, shared_state.lock)
                self.assertFalse(shared_state.values["device"])
                self.assertEqual(when == "connected", maintain.called)
                warn.assert_not_called()

    def test_jobs_of_the_first_release_survive_the_removed_folder_mapping(self):
        store = haul.haul_store
        old = store._schema.replace(
            "    done_dir TEXT NOT NULL,",
            "    done_dir TEXT NOT NULL,\n    import_root TEXT NOT NULL,",
        )
        self.assertIn("import_root", old)
        with sqlite3.connect(self.values["dbfile"]) as conn:
            conn.execute(old)
            conn.execute(
                "INSERT INTO haul_downloads (package_id, title, url, done_dir,"
                " import_root, target_dir, nonce, submitted_at, state) VALUES"
                " ('Quasarr_a', 'A', 'https://haul.invalid', '/downloads',"
                " '/mnt/downloads', 'Quasarr/A', 'n', 1, 'attached')"
            )
        conn.close()
        instance = ("https://haul.invalid", "/downloads")
        for _ in range(2):
            store.claim(shared_state, "Quasarr_b", "B", instance, "Quasarr/B")
        jobs = store.jobs(shared_state)
        self.assertEqual(["Quasarr_a", "Quasarr_b"], [j["package_id"] for j in jobs])
        self.assertNotIn("import_root", jobs[0].keys())

    def test_removed_jobs_of_a_dead_server_do_not_block_a_new_address(self):
        self.assertEqual(self.request("/settings", self.candidate)[0], 200)
        config = haul_config(shared_state)
        for package_id in ("Quasarr_a", "Quasarr_b"):
            haul.haul_store.claim(
                shared_state,
                package_id,
                package_id,
                (config["url"], config["done_dir"]),
                haul.release_folder(package_id, ()),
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

    def test_pyload_is_validated_saved_and_kept_while_it_owns_jobs(self):
        candidate = {
            "backend": "pyload",
            "url": "http://pyload.invalid:8000/",
            "token": "pl_synthetic-key",
        }
        with (
            patch(
                "quasarr.downloads.backends.pyload.validate_config",
                return_value=dict(self.validate.return_value),
            ) as validate,
            patch.object(web_server, "serve_setup", side_effect=lambda app: app),
            patch.object(web_server, "finish_setup_step") as finish,
        ):
            app = downloader_config(shared_state)
            self.assertIn(b"/pyload", self.request("/", app=app)[1])
            self.assertIn(b'name="token"', self.request("/pyload", app=app)[1])
            status, body = self.request(
                "/api/setup/downloader", candidate, form=True, app=app
            )
            self.assertEqual(status, 200)
            finish.assert_called_once()
            self.assertNotIn(candidate["token"].encode(), body)
            self.assertNotIn(
                candidate["token"].encode(),
                Path(self.values["configfile"]).read_bytes(),
            )
            self.assertEqual(selected_backend(shared_state), "pyload")
            self.assertTrue(downloader_configured(shared_state))
            self.assertEqual(
                pyload_config(shared_state),
                {
                    "url": "http://pyload.invalid:8000",
                    "token": candidate["token"],
                    "done_dir": "/downloads",
                },
            )
            _, body = self.request("/status")
            self.assertEqual(set(json.loads(body)["backends"]), {"pyload"})
            self.assertNotIn(candidate["token"].encode(), body)
            self.assertFalse(haul_config(shared_state))

            # The saved key never goes to another address.
            validate.reset_mock()
            moved = dict(candidate, url="http://other.invalid", token="")
            self.assertEqual(self.request("/settings", moved)[0], 400)
            with self.jobs("pyload"):
                other = dict(candidate, url="http://other.invalid")
                self.assertEqual(self.request("/settings", other)[0], 409)
                validate.assert_not_called()
                rotated = dict(candidate, token="pl_new-key")
                self.assertEqual(self.request("/settings", rotated)[0], 200)
            self.assertEqual(pyload_config(shared_state)["token"], "pl_new-key")

            # Switching keeps the saved server for later.
            self.assertEqual(self.request("/settings", self.candidate)[0], 200)
            self.assertEqual(selected_backend(shared_state), "haul")
            kept = dict(candidate, token="", activate=False)
            self.assertEqual(self.request("/settings", kept)[0], 200)
            self.assertFalse(validate.call_args.kwargs["configure"])
            self.assertEqual(selected_backend(shared_state), "haul")

    def test_pyload_worker_checks_the_server_and_reports_changes_once(self):
        Config("Downloader").save_many(
            {
                "backend": "pyload",
                "pyload_url": "http://pyload.invalid",
                "pyload_token": "pl_synthetic-key",
                "pyload_done_dir": "/downloads",
            }
        )
        self.assertFalse(submission_ready(shared_state))
        healthy = dict(self.validate.return_value)
        broken = dict(healthy, ready=False, reason="pyLoad rejected the API key.")
        with (
            patch.object(lifecycle, "configure_error_log"),
            patch.object(
                lifecycle,
                "time",
                Mock(sleep=Mock(side_effect=[None, None, KeyboardInterrupt])),
            ) as clock,
            patch(
                "quasarr.downloads.backends.pyload.validate_config",
                side_effect=[healthy, healthy, RuntimeError("pl_synthetic-key")],
            ),
            patch.object(lifecycle, "info") as info,
            patch.object(lifecycle, "warn") as warn,
        ):
            lifecycle.pyload_connection(self.values, shared_state.lock)
        self.assertEqual([60, 60, 30], [c.args[0] for c in clock.sleep.call_args_list])
        info.assert_called_once()
        warn.assert_called_once()
        self.assertNotIn("pl_synthetic-key", str(warn.call_args))
        self.assertFalse(submission_ready(shared_state))
        shared_state.update("pyload_health", broken)
        self.assertEqual(
            lifecycle.pyload_health(shared_state)["reason"], broken["reason"]
        )
