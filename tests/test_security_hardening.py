import io
import os
import socket
import unittest
from collections import deque
from http.cookies import SimpleCookie
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import requests
from bottle import Bottle
from urllib3 import HTTPResponse

from quasarr.providers import auth, public_http


class PublicHTTPTests(unittest.TestCase):
    @staticmethod
    def dns_record(address):
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443)

    def test_refuses_non_public_dns_records(self):
        for address in (
            "127.0.0.1",
            "10.0.0.1",
            "169.254.1.1",
            "::1",
            "::ffff:127.0.0.1",
            "fc00::1",
            "ff02::1",
        ):
            with (
                self.subTest(address=address),
                public_http.public_http_session() as session,
                patch.object(
                    public_http.socket,
                    "getaddrinfo",
                    return_value=[self.dns_record("8.8.8.8"), self.dns_record(address)],
                ),
                self.assertRaises(requests.exceptions.InvalidURL),
            ):
                session.get("https://source.invalid/")

    def test_https_pool_pins_ip_and_preserves_tls_identity(self):
        with (
            public_http.public_http_session() as session,
            patch.object(
                public_http.socket,
                "getaddrinfo",
                return_value=[self.dns_record("8.8.8.8")],
            ),
        ):
            request = requests.Request("GET", "https://source.invalid:8443/").prepare()
            pool = session.get_adapter(request.url).get_connection_with_tls_context(
                request, verify=True
            )
        self.assertEqual(pool.host, "8.8.8.8")
        self.assertEqual(pool.port, 8443)
        self.assertEqual(pool.assert_hostname, "source.invalid")
        self.assertEqual(pool.conn_kw["server_hostname"], "source.invalid")
        self.assertEqual(request.headers["Host"], "source.invalid:8443")

    def test_redirect_is_checked_before_the_next_connection(self):
        redirected = HTTPResponse(
            status=302,
            headers={"Location": "https://next.invalid/"},
            body=io.BytesIO(b""),
            preload_content=False,
        )
        with (
            public_http.public_http_session() as session,
            patch.object(
                public_http.socket,
                "getaddrinfo",
                side_effect=[
                    [self.dns_record("8.8.8.8")],
                    [self.dns_record("127.0.0.1")],
                ],
            ) as resolve,
            patch(
                "urllib3.HTTPSConnectionPool.urlopen", return_value=redirected
            ) as send,
            self.assertRaises(requests.exceptions.InvalidURL),
        ):
            session.get("https://source.invalid/")
        send.assert_called_once()
        self.assertEqual(
            [call.args[0] for call in resolve.call_args_list],
            ["source.invalid", "next.invalid"],
        )


class BrowserAuthTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.multiple(
                auth,
                _AUTH_TYPE="form",
                _AUTH_USER="tester",
                _AUTH_PASS="secret",
                _login_failures=deque(),
                _browser_sessions={},
            )
        )
        self.app = Bottle()
        self.app.get("/")(lambda: "Signed in")
        auth.add_auth_routes(self.app)
        auth.add_auth_hook(self.app)

    def request(self, path, *, password=None, cookie=None, **headers):
        environ = {}
        setup_testing_defaults(environ)
        environ.update(
            PATH_INFO=path,
            REMOTE_ADDR="192.0.2.1",
            SERVER_PROTOCOL="HTTP/1.1",
            **headers,
        )
        if password is not None:
            body = urlencode({"username": "tester", "password": password}).encode()
            environ.update(
                REQUEST_METHOD="POST",
                CONTENT_TYPE="application/x-www-form-urlencoded",
                CONTENT_LENGTH=str(len(body)),
            )
            environ["wsgi.input"] = io.BytesIO(body)
        if cookie is not None:
            environ["HTTP_COOKIE"] = cookie
        result = []
        b"".join(
            self.app(
                environ,
                lambda status, headers, *_: result.append(
                    (int(status.split()[0]), dict(headers))
                ),
            )
        )
        return result[0]

    def test_logout_revokes_only_its_session_and_deletes_the_secure_cookie(self):
        def login():
            status, headers = self.request("/login", password="secret")
            self.assertEqual(status, 303)
            session = SimpleCookie(headers["Set-Cookie"])
            self.assertTrue(session["quasarr_session"]["secure"])
            return session["quasarr_session"].OutputString(attrs=[])

        with patch.dict(os.environ, {"QUASARR_SECURE_COOKIES": "true"}):
            first, second = login(), login()
            self.assertEqual(self.request("/", cookie=first)[0], 200)
            status, headers = self.request("/logout", cookie=first)
            self.assertEqual(status, 303)
            self.assertIn("Secure", headers["Set-Cookie"])
            self.assertEqual(self.request("/", cookie=first)[0], 303)
            self.assertEqual(self.request("/", cookie=second)[0], 200)

    def test_failed_logins_are_throttled_and_recover_after_the_window(self):
        with patch.object(auth.time, "monotonic", return_value=100) as now:
            for attempt in range(auth._LOGIN_FAILURES_PER_IP):
                self.assertEqual(
                    self.request(
                        "/login",
                        password="wrong",
                        HTTP_X_FORWARDED_FOR=f"192.0.2.{attempt}",
                    )[0],
                    200,
                )
            status, headers = self.request("/login", password="wrong")
            self.assertEqual(status, 429)
            self.assertEqual(headers["Retry-After"], "60")
            now.return_value += auth._LOGIN_WINDOW_SECONDS
            self.assertEqual(self.request("/login", password="secret")[0], 303)
