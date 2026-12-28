import io
import tempfile
import unittest
from pathlib import Path
from threading import RLock
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from bottle import Bottle

from quasarr.api import create_helper_dispatch
from quasarr.api.companion import setup_companion_routes
from quasarr.api.config.sponsors import setup_sponsors_settings
from quasarr.providers import auth, shared_state
from quasarr.storage.config import Config


class SponsorsSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ini = directory / "Quasarr.ini"
        self.enterContext(
            patch.object(
                shared_state,
                "values",
                {
                    "configfile": str(self.ini),
                    "dbfile": str(directory / "Quasarr.db"),
                },
            )
        )
        self.enterContext(patch.object(shared_state, "lock", RLock()))
        self.enterContext(patch.dict("os.environ", {"QUASARR_HELPER_SOCKET": "local"}))
        self.enabled = self.enterContext(
            patch.object(auth, "is_auth_enabled", return_value=True)
        )
        self.enterContext(patch.object(auth, "is_form_auth", return_value=False))
        self.enterContext(patch.object(auth, "_AUTH_USER", "admin"))
        self.enterContext(patch.object(auth, "_AUTH_PASS", "synthetic-password"))
        self.app = Bottle()
        self.app.catchall = False
        auth.add_auth_hook(self.app)
        setup_sponsors_settings(self.app)

    def call(
        self,
        fields=None,
        *,
        authenticated=True,
        path="/settings/github",
        app=None,
        revision=None,
    ):
        environ = {}
        setup_testing_defaults(environ)
        environ["PATH_INFO"] = path
        if authenticated:
            environ["HTTP_AUTHORIZATION"] = "Basic YWRtaW46c3ludGhldGljLXBhc3N3b3Jk"
        if revision is not None:
            environ["HTTP_X_HELPER_REVISION"] = revision
        if fields is not None:
            data = urlencode(fields).encode()
            environ.update(
                REQUEST_METHOD="POST",
                CONTENT_TYPE="application/x-www-form-urlencoded",
                CONTENT_LENGTH=str(len(data)),
                **{"wsgi.input": io.BytesIO(data)},
            )
        status = []
        result = (app or self.app)(environ, lambda code, *_: status.append(code))
        return int(status[0].split()[0]), b"".join(result).decode()

    def test_device_flow_enforces_interval_and_encrypts_secrets(self):
        _, page = self.call()
        csrf = page.split('name="csrf" value="')[1].split('"')[0]

        def action(name, **fields):
            return self.call({"action": name, "csrf": csrf, **fields})

        with (
            patch("quasarr.api.config.sponsors.DeviceFlow._post") as post,
            patch(
                "quasarr.api.config.sponsors.time.monotonic", return_value=100
            ) as clock,
        ):
            post.side_effect = [
                {
                    "device_code": "private-device",
                    "user_code": "ABCD-1234",
                    "interval": 5,
                    "expires_in": 90,
                },
                {"error": "authorization_pending"},
                {"error": "slow_down"},
                {"access_token": "private-token"},
            ]
            self.assertEqual(action("connect")[0], 303)
            self.assertIn("ABCD-1234", self.call()[1])
            self.assertNotIn("private-device", action("check")[1])
            self.assertEqual(post.call_count, 1)
            clock.return_value = 105
            action("check")
            clock.return_value = 110
            action("check")
            clock.return_value = 115
            action("check")
            self.assertEqual(post.call_count, 3)
            clock.return_value = 120
            self.assertIn("GitHub connected.", action("check")[1])

        _, page = action("twocaptcha", credential="private-provider")
        self.assertIn('value="***"', page)
        for secret in ("private-token", "private-provider"):
            self.assertNotIn(secret, page)
            self.assertNotIn(secret, self.ini.read_text())
        self.assertEqual(Config("SponsorsHelper").get("github_token"), "private-token")
        self.assertEqual(Config("SponsorsHelper").get("twocaptcha"), "private-provider")
        action("twocaptcha", credential="***")
        self.assertEqual(Config("SponsorsHelper").get("twocaptcha"), "private-provider")
        action("disconnect")
        self.assertFalse(Config("SponsorsHelper").get("github_token"))
        self.assertFalse(shared_state.values["helper_active"])

    def test_legacy_deathbycaptcha_can_be_added_to_the_ini(self):
        self.ini.write_text(
            "[SponsorsHelper]\ndeathbycaptcha = synthetic-legacy-credential\n",
            encoding="utf-8",
        )
        from quasarr.api.config.sponsors import runtime_settings

        self.assertEqual(
            runtime_settings()["deathbycaptcha"], "synthetic-legacy-credential"
        )
        stored = self.ini.read_text(encoding="utf-8")
        self.assertIn("deathbycaptcha = secret|", stored)
        self.assertNotIn("synthetic-legacy-credential", stored)

    def test_account_status_referral_and_hidden_legacy_credential(self):
        import time

        from quasarr.api.config.sponsors import github_status, runtime_settings

        config = Config("SponsorsHelper")
        config.save("deathbycaptcha", "synthetic-legacy-credential")
        self.assertEqual(github_status()[:2], ("none", "Not signed in"))
        config.save("github_token", "synthetic-github-token")
        self.assertEqual(github_status()[0], "warn")
        shared_state.update("helper_active", True)
        shared_state.update("helper_last_seen", time.time())
        self.assertEqual(github_status()[0], "ok")
        _, page = self.call()
        self.assertIn("status-light ok", page)
        self.assertIn('href="https://2captcha.com/"', page)
        self.assertIn("Get a 2Captcha key", page)
        shared_state.update(
            "helper_entitlement", {"kind": "contributor", "days_left": 24}
        )
        self.assertIn("24 days left", self.call()[1])
        shared_state.update("helper_entitlement", {"kind": "monthly_sponsor"})
        self.assertIn("While Sponsoring Monthly", self.call()[1])
        shared_state.update("helper_entitlement", {"kind": "owner"})
        self.assertEqual(github_status()[1], "Permanent")
        self.assertIn("Permanent", self.call()[1])
        shared_state.update("helper_entitlement", {"kind": "guest"})
        self.assertEqual(github_status()[1], "Permanent")
        guest_page = self.call()[1]
        self.assertIn("Permanent", guest_page)
        self.assertNotIn("Until", guest_page)
        self.assertNotIn("Sign in to GitHub", page)
        self.assertNotIn("DeathByCaptcha", page)
        self.assertNotIn("synthetic-legacy-credential", page)
        self.assertEqual(
            runtime_settings()["deathbycaptcha"], "synthetic-legacy-credential"
        )

    def test_missing_runtime_explains_the_official_docker_image(self):
        with patch.dict("os.environ", {"QUASARR_HELPER_SOCKET": ""}):
            status, page = self.call()
        self.assertEqual(200, status)
        self.assertIn('href="/settings"', page)
        self.assertIn("status-light warn", page)
        self.assertIn('data-msg="Needs the official Docker image"', page)
        self.assertIn(
            "GitHub sign-in and automatic CAPTCHA solving need the official "
            "Quasarr Docker image. They are unavailable in this installation.",
            page,
        )
        self.assertNotIn("Sign in to GitHub", page)
        self.assertNotIn('name="csrf"', page)

    def test_twocaptcha_balance_line_and_endpoint(self):
        import json as jsonlib

        import requests

        config = Config("SponsorsHelper")
        path = "/settings/github/balance"
        # Without a saved key the page omits the line and the endpoint abstains.
        status, body = self.call(path=path)
        self.assertEqual(status, 200)
        self.assertEqual(jsonlib.loads(body), {"available": False})
        self.assertNotIn('id="twocaptcha-balance"', self.call()[1])

        config.save("twocaptcha", "private-provider")
        self.assertIn('id="twocaptcha-balance"', self.call()[1])

        with patch("quasarr.api.config.sponsors.requests.get") as get:
            get.return_value.raise_for_status.return_value = None
            get.return_value.json.return_value = {"status": 1, "request": "12.3456"}
            status, body = self.call(path=path)
        self.assertEqual(status, 200)
        self.assertEqual(jsonlib.loads(body), {"available": True, "credits": "12.35"})
        # The stored key is sent to 2Captcha, never rendered to the page.
        self.assertEqual(get.call_args.kwargs["params"]["key"], "private-provider")
        self.assertNotIn("private-provider", self.call()[1])

        with patch(
            "quasarr.api.config.sponsors.requests.get",
            side_effect=requests.RequestException("down"),
        ):
            self.assertEqual(
                jsonlib.loads(self.call(path=path)[1]), {"available": False}
            )

        with patch("quasarr.api.config.sponsors.requests.get") as get:
            get.return_value.raise_for_status.return_value = None
            get.return_value.json.return_value = {
                "status": 0,
                "request": "ERROR_WRONG_USER_KEY",
            }
            self.assertEqual(
                jsonlib.loads(self.call(path=path)[1]), {"available": False}
            )

        self.assertEqual(self.call(path=path, authenticated=False)[0], 401)

    def test_requires_admin_auth_and_csrf(self):
        self.assertEqual(self.call(authenticated=False)[0], 401)
        self.assertEqual(self.call({"action": "connect", "csrf": "forged"})[0], 403)
        self.enabled.return_value = False
        self.assertEqual(self.call()[0], 200)

    def test_runtime_secret_route_and_revision_are_private(self):
        config = Config("SponsorsHelper")
        config.save("github_token", "private-token")
        runtime = "/sponsors_helper/api/runtime/"
        self.assertEqual(self.call(path=runtime)[0], 404)
        private = Bottle()
        setup_companion_routes(private, private=True)
        status, page = self.call(path=runtime, app=private)
        self.assertEqual(status, 200)
        self.assertIn("private-token", page)
        credentials = "/sponsors_helper/api/credentials/AL/"
        self.assertEqual(
            self.call(path=credentials, app=private, revision="stale")[0], 402
        )

    def test_local_dispatch_requires_current_revision_and_activation(self):
        Config("SponsorsHelper").save("github_token", "private-token")
        dispatch = create_helper_dispatch()

        def call(operation, *, method="get", revision=None, payload=None):
            return dispatch(
                {
                    "method": method,
                    "path": f"/sponsors_helper/api/{operation}/",
                    "revision": revision,
                    "payload": payload,
                }
            )

        status, settings = call("runtime")
        self.assertEqual(status, 200)
        revision = settings["revision"]
        self.assertEqual(call("credentials/AL", revision=revision)[0], 402)
        self.assertEqual(
            call(
                "set_sponsor_status",
                method="put",
                revision="stale",
                payload={"activate": True},
            )[0],
            402,
        )
        self.assertEqual(
            call(
                "set_sponsor_status",
                method="put",
                revision=revision,
                payload={"activate": True},
            )[0],
            200,
        )
        self.assertEqual(call("credentials/AL", revision=revision)[0], 404)
        Config("SponsorsHelper").save("github_token", "rotated-token")
        self.assertEqual(call("credentials/AL", revision=revision)[0], 402)

    def test_vip_expiry_blocks_local_calls_and_renders_the_same_date(self):
        from datetime import UTC, datetime

        Config("SponsorsHelper").save("github_token", "synthetic-token")
        dispatch = create_helper_dispatch()
        _, settings = dispatch(
            {"method": "get", "path": "/sponsors_helper/api/runtime/"}
        )
        expiry = datetime(2030, 8, 2, 12, tzinfo=UTC).timestamp()
        activation = {
            "method": "put",
            "path": "/sponsors_helper/api/set_sponsor_status/",
            "revision": settings["revision"],
            "payload": {
                "activate": True,
                "entitlement": {"kind": "vip_guest", "expires_at": expiry},
            },
        }
        credentials = {
            "method": "get",
            "path": "/sponsors_helper/api/credentials/AL/",
            "revision": settings["revision"],
        }
        with patch("time.time", return_value=expiry - 1) as time:
            self.assertEqual(dispatch(activation)[0], 200)
            self.assertEqual(dispatch(credentials)[0], 404)
            self.assertIn("Until 2030-08-02", self.call()[1])
            time.return_value = expiry
            self.assertEqual(dispatch(credentials)[0], 402)
            self.assertIn("Expired on 2030-08-02", self.call()[1])
            activation["payload"]["activate"] = False
            self.assertEqual(dispatch(activation)[0], 200)
            self.assertFalse(shared_state.values["helper_active"])
            self.assertNotIn(str(expiry), self.ini.read_text())
