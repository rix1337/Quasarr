"""Exercise the real startup path through the first site setup without a listener."""

import base64
import configparser
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from bs4 import BeautifulSoup

import quasarr
from quasarr.providers import auth, shared_state
from quasarr.storage import config
from quasarr.storage.setup.address import configure_advertised_address
from quasarr.storage.setup.downloader import downloader_config
from quasarr.storage.setup.hostnames import hostname_credentials_config


class OnboardingReached(Exception):
    pass


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(directory))
        Path("Quasarr.conf").write_text(directory)
        self.enterContext(
            patch.dict(
                os.environ, {"INTERNAL_ADDRESS": "http://ui.invalid:8080"}, clear=True
            )
        )
        self.enterContext(patch.object(auth, "_BROWSER_ACTION_SECRET", b"before setup"))
        self.enterContext(patch.object(auth, "_AUTH_PASS", ""))
        self.enterContext(patch.object(shared_state, "values", {}))
        self.enterContext(patch.object(shared_state, "lock", None))
        self.enterContext(patch.object(config, "_encryption_params", {}))
        self.enterContext(patch.object(quasarr, "configure_error_log"))
        self.enterContext(patch.object(quasarr.multiprocessing, "set_start_method"))
        manager = self.enterContext(
            patch.object(quasarr.multiprocessing, "Manager")
        ).return_value.__enter__.return_value
        manager.dict.side_effect = dict
        manager.Lock.side_effect = threading.Lock
        self.serve = self.enterContext(
            patch.object(
                quasarr.web_server, "serve_setup", side_effect=OnboardingReached
            )
        )

    def start(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(OnboardingReached):
            quasarr.run()
        app = self.serve.call_args.args[0]
        app.catchall = False
        return app

    def request(self, app, path, key=None, *, method="GET", fields=None, **headers):
        env = {}
        setup_testing_defaults(env)
        env.update(
            PATH_INFO=path, REQUEST_METHOD=method, **{"quasarr.setup": True}, **headers
        )
        if fields is not None:
            payload = urlencode(fields).encode()
            env.update(
                REQUEST_METHOD="POST",
                CONTENT_TYPE="application/x-www-form-urlencoded",
                CONTENT_LENGTH=str(len(payload)),
            )
            env["wsgi.input"] = io.BytesIO(payload)
        if key is not None:
            env["HTTP_X_API_KEY"] = key
        statuses = []
        body = b"".join(
            app(env, lambda status, *_: statuses.append(int(status.split()[0])))
        )
        return statuses[0], body

    def test_passwordless_upgrade_and_first_login_log(self):
        with (
            patch.dict(os.environ, {"USER": "", "PASS": ""}),
            patch.multiple(auth, _AUTH_USER="", _AUTH_PASS="", _SECRET_KEY=b""),
            redirect_stdout(io.StringIO()) as output,
        ):
            auth.initialize_container_admin(Path.cwd(), existing=True)
            self.assertFalse(auth.is_auth_enabled())
            self.assertFalse(Path("admin-password").exists())
            auth.initialize_container_admin(Path.cwd())
            password = Path("admin-password").read_text().strip()
            auth.initialize_container_admin(Path.cwd(), existing=True)
            self.assertEqual(output.getvalue().count(password), 1)
            with patch.dict(os.environ, {"PASS": "synthetic-override"}):
                auth.initialize_container_admin(Path.cwd(), existing=True)
                self.assertNotIn("synthetic-override", output.getvalue())

    def test_container_admin_protects_and_persists_advertised_address(self):
        self.start()
        folder = Path.cwd()
        with patch.multiple(
            auth, _AUTH_USER="", _AUTH_PASS="", _AUTH_TYPE="basic", _SECRET_KEY=b""
        ):
            auth.initialize_container_admin(folder)
            password_file = folder / "admin-password"
            password = password_file.read_text().strip()
            self.assertEqual(0o600, password_file.stat().st_mode & 0o777)
            self.assertGreaterEqual(len(password), 32)
            authorization = (
                "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
            )

            def save(app):
                self.assertEqual(401, self.request(app, "/")[0])
                headers = {"HTTP_AUTHORIZATION": authorization}
                status, body = self.request(app, "/", **headers)
                self.assertEqual(200, status)
                self.assertNotIn(password.encode(), body)
                csrf = BeautifulSoup(body, "html.parser").select_one('[name="csrf"]')[
                    "value"
                ]
                fields = {"address": "https://quasarr.invalid", "csrf": csrf}
                self.assertEqual(
                    403,
                    self.request(
                        app,
                        "/",
                        fields=fields,
                        HTTP_AUTHORIZATION=authorization,
                        HTTP_COOKIE="quasarr_session=another-session",
                    )[0],
                )
                self.assertEqual(
                    200, self.request(app, "/", fields=fields, **headers)[0]
                )

            self.serve.side_effect = save
            settings = config.Config("Settings")
            address = configure_advertised_address(settings)
            self.assertEqual("https://quasarr.invalid:443", address)
            auth.initialize_container_admin(folder)
            self.assertEqual(password, auth._AUTH_PASS)
            with patch.dict(os.environ, USER="operator", PASS="synthetic-override"):
                auth.initialize_container_admin(folder)
                self.assertEqual(
                    ("operator", "synthetic-override"),
                    (auth._AUTH_USER, auth._AUTH_PASS),
                )
            self.assertEqual(password, password_file.read_text().strip())

    def test_browser_runtime_gets_an_answer_before_setup_can_block(self):
        answered = threading.Event()
        answers = []

        def serve(_socket_path, dispatch):
            for path in ("ping", "runtime"):
                answers.append(
                    dispatch({"method": "get", "path": f"/sponsors_helper/api/{path}/"})
                )
            answered.set()

        def first_slow_step(_dbfile):
            self.assertTrue(answered.wait(5))
            raise OnboardingReached

        ipc = types.ModuleType("quasarr_local_ipc")
        ipc.serve = serve
        with (
            patch.dict(sys.modules, {"quasarr_local_ipc": ipc}),
            patch.dict(os.environ, {"QUASARR_HELPER_SOCKET": "helper.sock"}),
            patch.object(quasarr.DataBase, "maintain", side_effect=first_slow_step),
            redirect_stdout(io.StringIO()),
            self.assertRaises(OnboardingReached),
        ):
            quasarr.run()
        self.assertEqual(
            [(200, "pong"), (503, {"error": "Quasarr is starting"})], answers
        )

    def test_legacy_solver_url_is_ignored_and_pruned_without_losing_state(self):
        self.start()
        ini = Path(shared_state.values["configfile"])
        key = config.Config("API").get("key")
        config.Config("SponsorsHelper").save("github_token", "synthetic-token")
        with ini.open("a") as stream:
            stream.write(
                "\n[FlareSolverr]\nurl = http://legacy.invalid:8191/v1\ncustom = keep\n"
            )
        from quasarr.providers.solver_transport import embedded_solver_url

        with patch.dict(os.environ, {"QUASARR_BROWSER_SOCKET": ""}):
            self.assertIsNone(embedded_solver_url())
        self.assertEqual(
            {"FlareSolverr": ["url"]}, config.Config.prune_unsupported_keys(ini)
        )
        self.assertEqual({}, config.Config.prune_unsupported_keys(ini))
        self.assertIn("custom = keep", ini.read_text())
        self.assertNotIn("legacy.invalid", ini.read_text())
        self.assertEqual(key, config.Config("API").get("key"))
        self.assertEqual(
            "synthetic-token", config.Config("SponsorsHelper").get("github_token")
        )
        with patch.dict(os.environ, {"QUASARR_BROWSER_SOCKET": "/tmp/browser.sock"}):
            self.assertTrue(embedded_solver_url().startswith("unix+json://"))

    def test_browser_login_accepts_unicode_credentials(self):
        with patch.multiple(
            auth, _AUTH_USER="Prüfung", _AUTH_PASS="café", _AUTH_TYPE="form"
        ):
            app = self.start()
            self.assertIn(self.request(app, "/")[0], (302, 303))
            self.assertNotIn(b"browser-key", self.request(app, "/login")[1])
            status, _ = self.request(
                app, "/login", fields={"username": "Prüfung", "password": "café"}
            )
            self.assertIn(status, (302, 303))

    def test_jdownloader_save_keeps_verified_device_name_and_credentials(self):
        self.start()
        with redirect_stdout(io.StringIO()), self.assertRaises(OnboardingReached):
            downloader_config(shared_state)
        app = self.serve.call_args.args[0]
        with patch.object(shared_state, "set_device", return_value=True) as connect:
            status, _ = self.request(
                app,
                "/api/store_jdownloader",
                fields={
                    "user": "prüfung@example.invalid",
                    "pass": "café",
                    "device": "Büro + Küche",
                },
            )
            self.assertEqual(status, 200)
            connect.assert_called_once_with(
                "prüfung@example.invalid", "café", "Büro + Küche"
            )
            self.assertEqual(config.Config("JDownloader").get("device"), "Büro + Küche")

    def test_stale_login_page_cannot_submit_or_skip_another_site(self):
        self.start()
        with redirect_stdout(io.StringIO()), self.assertRaises(OnboardingReached):
            hostname_credentials_config(shared_state, "xx", "example.invalid")
        app = self.serve.call_args.args[0]
        with (
            patch("quasarr.storage.setup.hostnames.Config") as settings,
            patch("quasarr.storage.setup.hostnames.DataBase") as db,
            patch.object(quasarr.web_server, "finish_setup_step") as finish,
        ):
            for suffix in ("", "/skip"):
                status, _ = self.request(
                    app, "/api/credentials/YY" + suffix, method="POST"
                )
                self.assertEqual(status, 409)
            settings.assert_not_called()
            db.assert_not_called()
            finish.assert_not_called()
            status, _ = self.request(app, "/api/credentials/xx/skip", method="POST")
            self.assertEqual(status, 200)
            finish.assert_called_once()

    def test_onboarding_has_a_working_key_and_reuses_it_after_restart(self):
        app = self.start()
        status, html = self.request(app, "/")
        self.assertEqual(status, 200)
        key = json.loads(
            BeautifulSoup(html, "html.parser").select_one("#browser-key").string
        )
        self.assertEqual(self.request(app, "/api/sites")[0], 401)
        self.assertEqual(self.request(app, "/api/sites", "incorrect")[0], 403)
        status, payload = self.request(app, "/api/sites", key)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["sites"], [])
        self.assertTrue(key and key not in Path("Quasarr.ini").read_text())
        token = BeautifulSoup(html, "html.parser").select_one(
            'meta[name="browser-action"]'
        )["content"]
        config._encryption_params.clear()
        auth._BROWSER_ACTION_SECRET = b"new process"
        restarted = self.start()
        self.assertEqual(self.request(restarted, "/api/sites", key)[0], 200)
        page = BeautifulSoup(self.request(restarted, "/")[1], "html.parser")
        self.assertEqual(
            page.select_one('meta[name="browser-action"]')["content"], token
        )

    def test_from_folder_choice_through_first_site_to_runtime_and_restart(self):
        Path("Quasarr.conf").unlink()
        folder = Path.cwd() / "Prüfung"
        steps = []

        def complete(app):
            app.catchall = False
            server = quasarr.web_server.Server()
            done = threading.Event()
            server.routes = (app, done, True)
            status, html = self.request(server, "/")
            self.assertEqual(status, 200)
            page = BeautifulSoup(html, "html.parser")
            if page.select_one('a[href="/jdownloader"]'):
                self.assertIsNotNone(page.select_one('a[href="/haul"]'))
                status, html = self.request(server, "/jdownloader")
                self.assertEqual(status, 200)
                page = BeautifulSoup(html, "html.parser")
            if page.select_one("#sites"):
                key = json.loads(page.select_one("#browser-key").string)
                self.assertEqual(self.request(server, "/api/sites", key)[0], 200)
                self.assertEqual(
                    self.request(server, "/api/sites/finish-setup", key, method="POST")[
                        0
                    ],
                    400,
                )
                self.assertFalse(done.is_set())
                data = json.dumps({"hostname": "fx.invalid"}).encode()
                status, _ = self.request(
                    server,
                    "/api/sites/fx",
                    key,
                    method="PUT",
                    CONTENT_TYPE="application/json",
                    CONTENT_LENGTH=str(len(data)),
                    **{"wsgi.input": io.BytesIO(data)},
                )
                self.assertEqual(status, 200)
                target = "/api/sites/finish-setup"
                status, _ = self.request(server, target, key, method="POST")
            else:
                fields = {
                    "/api/config": {"config_path": str(folder)},
                    "/api/arr/client": {"client": "radarr"},
                    "/api/radarr/save": {
                        "url": "http://radarr.invalid",
                        "api_key": "fixture",
                    },
                    "/api/store_jdownloader": {
                        "user": "prüfung@example.invalid",
                        "pass": "café",
                        "device": "Büro",
                    },
                }
                target = next(
                    form["action"]
                    for form in page.select("form[action]")
                    if form["action"] in fields
                )
                status, _ = self.request(
                    server,
                    target,
                    fields=fields[target],
                )
            steps.append(target)
            self.assertEqual(status, 200)
            self.assertTrue(done.is_set(), target)
            return True

        self.serve.side_effect = complete
        with (
            redirect_stdout(io.StringIO()),
            patch.object(quasarr.multiprocessing, "Process"),
            patch(
                "quasarr.storage.setup.radarr._verify_credentials",
                return_value=(True, None),
            ),
            patch.object(shared_state, "set_device", return_value=True),
            patch.object(quasarr, "get_api") as api,
        ):
            quasarr.run()
            self.assertEqual(
                steps,
                [
                    "/api/config",
                    "/api/sites/finish-setup",
                    "/api/arr/client",
                    "/api/radarr/save",
                    "/api/store_jdownloader",
                ],
            )
            api.assert_called_once()
            self.assertTrue((folder / "Quasarr.db").is_file())
            key = config.Config("API").get("key")
            self.assertTrue(key)
            self.serve.side_effect = AssertionError("setup repeated after restart")
            config._encryption_params.clear()
            quasarr.run()
            self.assertEqual(api.call_count, 2)
            self.assertEqual(config.Config("API").get("key"), key)
            self.assertEqual(config.Config("Hostnames").get("fx"), "fx.invalid")
            self.assertEqual(config.Config("JDownloader").get("password"), "café")
            self.assertEqual(
                config.Config("JDownloader").get("user"), "prüfung@example.invalid"
            )

            # An update from a version without the downloader choice needs no setup.
            ini = folder / "Quasarr.ini"
            old = configparser.RawConfigParser()
            old.read(ini, encoding="utf-8")
            self.assertTrue(old.remove_section("Downloader"))
            with ini.open("w", encoding="utf-8") as file:
                old.write(file)
            quasarr.run()
            self.assertEqual(api.call_count, 3)
            self.assertEqual(config.Config("Downloader").get("backend"), "jdownloader")
            self.assertEqual(config.Config("JDownloader").get("password"), "café")

    def test_mismatched_database_preserves_api_key_until_explicit_recovery(self):
        self.start()
        original = config.Config("API").get("key")
        before = Path("Quasarr.ini").read_bytes()
        Path("Quasarr.db").rename("paired.db")
        config._encryption_params.clear()
        recovery = self.start()
        page = BeautifulSoup(self.request(recovery, "/")[1], "html.parser")
        self.assertIn("Restore", page.h2.text)
        self.assertEqual(
            self.request(recovery, "/regenerate-api-key", fields={})[0], 403
        )
        self.assertEqual(Path("Quasarr.ini").read_bytes(), before)
        Path("Quasarr.db").rename("unpaired.db")
        Path("paired.db").rename("Quasarr.db")
        config._encryption_params.clear()
        self.assertEqual(self.request(self.start(), "/api/sites", original)[0], 200)

    def test_recovery_can_start_over_without_the_original_database(self):
        self.start()
        original = config.Config("API").get("key")
        Path("Quasarr.db").unlink()
        config._encryption_params.clear()
        recovery = self.start()
        page = BeautifulSoup(self.request(recovery, "/")[1], "html.parser")
        form = page.select_one("form[action='/regenerate-api-key']")
        self.assertIsNotNone(form)
        status, _ = self.request(
            recovery,
            form["action"],
            fields={"csrf": form.select_one("[name=csrf]")["value"]},
        )
        self.assertEqual(status, 200)
        current = config.Config("API").get("key")
        self.assertTrue(current and current != original)
        self.assertEqual(self.request(self.start(), "/api/sites", current)[0], 200)
