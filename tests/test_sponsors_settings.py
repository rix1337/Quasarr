import inspect
import io
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from threading import RLock
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import requests
from bottle import Bottle
from test_sites_i18n import catalogs

from quasarr.api import create_helper_dispatch
from quasarr.api.companion import setup_companion_routes
from quasarr.api.config.sponsors import (
    BALANCE_LINES,
    SOLVING_PROBLEMS,
    save_twocaptcha_key,
    setup_sponsors_settings,
    solving_alert,
    solving_blocked,
)
from quasarr.providers import auth, shared_state, twocaptcha
from quasarr.providers.twocaptcha import cached_account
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

        with self.balance("5"):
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
        self.assertIn('href="/go/2c"', page)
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

    def test_referral_links_are_masked_behind_redirects(self):
        for code in ("2c", "ls", "dl"):
            with self.subTest(code=code):
                status, _ = self.call(path=f"/go/{code}")
                self.assertEqual(302, status)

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

    def balance(self, answer, status=1):
        """2Captcha answers every request with this balance or error."""
        reply = Mock()
        reply.json.return_value = {"status": status, "request": answer}
        return patch("quasarr.providers.twocaptcha.requests.get", return_value=reply)

    def endpoint(self):
        status, body = self.call(path="/settings/github/balance")
        self.assertEqual(200, status)
        return json.loads(body)

    def expire_cache(self):
        account = dict(shared_state.values["twocaptcha_account"], checked_at=0)
        shared_state.update("twocaptcha_account", account)

    def activate(self):
        Config("SponsorsHelper").save("github_token", "synthetic-github-token")
        shared_state.update("helper_active", True)
        shared_state.update("helper_last_seen", time.time())

    def save_key(self, value):
        csrf = self.call()[1].split('name="csrf" value="')[1].split('"')[0]
        return self.call({"action": "twocaptcha", "csrf": csrf, "credential": value})[1]

    def test_only_a_key_that_twocaptcha_accepts_is_saved(self):
        def saved():
            return Config("SponsorsHelper").get("twocaptcha")

        with self.balance("5"):
            self.assertNotIn('id="twocaptcha-error"', self.save_key("good-key"))
        self.assertEqual("good-key", saved())
        for error in ("ERROR_KEY_DOES_NOT_EXIST", "ERROR_WRONG_USER_KEY"):
            with self.balance(error, status=0):
                page = self.save_key("bad-key")
            self.assertIn("2Captcha rejected this API key. It was not saved.", page)
            self.assertEqual("good-key", saved())
        with patch(
            "quasarr.providers.twocaptcha.requests.get",
            side_effect=requests.RequestException("down"),
        ):
            self.assertIn("could not check this API key", self.save_key("other-key"))
        self.assertIn("Enter a valid 2Captcha API key.", self.save_key(" "))
        self.assertEqual("good-key", saved())
        # A refused key leaves the known balance of the saved one alone.
        self.assertEqual(("ok", "$5.00"), cached_account("good-key"))
        # An empty account is valid: it is saved, and solving shows as blocked.
        with self.balance("0"):
            self.save_key("empty-key")
        self.assertEqual("empty-key", saved())

    def test_balance_decides_between_fine_low_and_blocked(self):
        self.activate()
        Config("SponsorsHelper").save("twocaptcha", "private-provider")
        for answer, light, amount in (
            ("12.3456", "ok", "$12.34"),
            ("1", "ok", "$1.00"),
            ("0.999", "warn", "$0.99"),
            ("0.00001", "warn", "$0.00"),
            ("0", "error", "$0.00"),
            ("-0.10", "error", "-$0.10"),
        ):
            with self.subTest(answer=answer):
                shared_state.update("twocaptcha_account", {})
                with self.balance(answer) as get:
                    data = self.endpoint()
                self.assertEqual("private-provider", get.call_args[1]["params"]["key"])
                self.assertEqual(light, data["status"]["state"])
                self.assertEqual({"balance": amount}, data["balance"]["values"])
                self.assertEqual(light == "error", solving_blocked())
                if light == "ok":
                    self.assertIsNone(data["alert"])
                    continue
                self.assertEqual(light, data["alert"]["state"])
                self.assertEqual("Top up 2Captcha", data["alert"]["action"])
                self.assertIn(amount, self.call()[1])

    def test_missing_or_invalid_key_blocks_solving(self):
        self.assertIsNone(solving_alert())  # nobody signed in
        self.activate()
        self.assertEqual("Blocked · No 2Captcha key", self.endpoint()["status"]["key"])
        Config("SponsorsHelper").save("twocaptcha", "private-provider")
        self.assertFalse(solving_blocked())  # not checked yet
        with self.balance("ERROR_WRONG_USER_KEY", status=0):
            data = self.endpoint()
        self.assertEqual("Blocked · Invalid 2Captcha key", data["status"]["key"])
        page = self.call()[1]
        self.assertIn('<div class="solving-alert error" id="solving-alert"', page)
        self.assertIn("Automatic CAPTCHA solving inactive", page)
        self.assertNotIn("private-provider", page)
        # A stored DeathByCaptcha token still solves without 2Captcha.
        Config("SponsorsHelper").save("deathbycaptcha", "synthetic-legacy")
        self.assertFalse(solving_blocked())

    def test_pages_use_the_cached_balance_and_never_wait_for_twocaptcha(self):
        self.activate()
        Config("SponsorsHelper").save("twocaptcha", "private-provider")
        with self.balance("0") as get:
            self.call()
            get.assert_not_called()
            self.endpoint()
            self.endpoint()
            self.assertEqual(1, get.call_count)
            self.assertIn("Blocked · 2Captcha balance $0.00", self.call()[1])
            self.assertEqual(1, get.call_count)
        self.expire_cache()
        with patch(
            "quasarr.providers.twocaptcha.requests.get",
            side_effect=requests.RequestException("down"),
        ):
            # An outage keeps the last known balance.
            self.assertEqual("error", self.endpoint()["status"]["state"])
        self.expire_cache()
        with self.balance("5"), twocaptcha._checking:
            # While one request runs, others answer from the cache.
            self.assertEqual("error", self.endpoint()["status"]["state"])
        with self.balance("5"):
            self.assertEqual("ok", self.endpoint()["status"]["state"])
        path = "/settings/github/balance"
        self.assertEqual(401, self.call(path=path, authenticated=False)[0])

    def test_every_twocaptcha_text_is_translated(self):
        texts = {text for problem in SOLVING_PROBLEMS.values() for text in problem[1:]}
        texts |= {line for _, line in BALANCE_LINES.values()}
        texts.add("Access")
        source = inspect.getsource(save_twocaptcha_key)
        returned = set(re.findall(r'return "([^"]+)"', source))
        self.assertTrue(returned)
        texts |= returned
        for language, catalog in catalogs().items():
            for text in texts:
                with self.subTest(language=language, text=text):
                    self.assertEqual(
                        re.findall(r"{\w+}", text), re.findall(r"{\w+}", catalog[text])
                    )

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
