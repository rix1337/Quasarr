# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import deque
from functools import wraps
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlsplit

from bottle import abort, redirect, request, response

from quasarr.i18n import translate
from quasarr.providers.version import get_version
from quasarr.providers.web_server import asset_version
from quasarr.storage.config import Config, browser_action_secret
from quasarr.web.login import render_login

# Auth configuration from environment
_AUTH_USER = os.environ.get("USER", "")
_AUTH_PASS = os.environ.get("PASS", "")
_AUTH_TYPE = os.environ.get("AUTH", "form").lower()

# Cookie settings
_COOKIE_NAME = "quasarr_session"
_COOKIE_MAX_AGE = 30 * 24 * 60 * 60  # 30 days
_MAX_BROWSER_SESSIONS = 256
_browser_sessions = {}
_browser_sessions_lock = Lock()

_LOGIN_WINDOW_SECONDS = 60
_LOGIN_FAILURES_PER_IP = 8
_LOGIN_FAILURES_TOTAL = 60
_login_failures = deque()
_login_failures_lock = Lock()

# Stable secret derived from PASS (restart-safe)
_SECRET_KEY = hashlib.sha256(_AUTH_PASS.encode("utf-8")).digest()

_AUTH_MODE_ATTR = "__quasarr_auth_mode__"
_AUTH_MODE_PUBLIC = "public"
_AUTH_MODE_BROWSER = "browser"
_AUTH_MODE_API_KEY = "api_key"


# The folder chooser runs before there is a database.
_BROWSER_ACTION_SECRET = secrets.token_bytes(32)


def initialize_container_admin(config_path, *, existing=False):
    """Keep legacy access and print a new Docker password only on creation."""
    global _AUTH_USER, _AUTH_PASS, _SECRET_KEY
    user = os.environ.get("USER") or "admin"
    password = os.environ.get("PASS")
    if not password:
        path = Path(config_path) / "admin-password"
        if existing and not path.exists():
            print(
                translate(
                    "Keeping existing passwordless access. Set USER and PASS to enable login."
                ),
                flush=True,
            )
            return
        if not path.exists():
            with NamedTemporaryFile(mode="w", dir=config_path) as candidate:
                candidate.write(secrets.token_urlsafe(32) + "\n")
                candidate.flush()
                try:
                    os.link(candidate.name, path)
                    print(
                        translate(
                            "Quasarr first login | User: {user} | Password: {password}",
                            user=user,
                            password=path.read_text().strip(),
                        ),
                        flush=True,
                    )
                except FileExistsError:
                    pass
        password = path.read_text().strip()
        if not password:
            raise RuntimeError(
                "The admin-password file is empty. Set PASS to restore access."
            )
    _AUTH_USER = user
    _AUTH_PASS = password
    _SECRET_KEY = hashlib.sha256(password.encode("utf-8")).digest()


def initialize_browser_actions():
    global _BROWSER_ACTION_SECRET
    _BROWSER_ACTION_SECRET = browser_action_secret()


def browser_action_token():
    session = request.get_cookie(_COOKIE_NAME) or ""
    return hmac.digest(_BROWSER_ACTION_SECRET, session.encode(), "sha256").hex()


def require_browser_action(callback):
    """Require a form token in addition to the route's browser authentication."""

    @wraps(callback)
    def verified(*args, **kwargs):
        supplied = request.forms.get("csrf") or ""
        if not hmac.compare_digest(supplied.encode(), browser_action_token().encode()):
            abort(403, "Refresh the page and try again.")
        return callback(*args, **kwargs)

    return verified


def is_auth_enabled():
    """Check if authentication is enabled (both USER and PASS set)."""
    return bool(_AUTH_USER and _AUTH_PASS)


def is_form_auth():
    """Check if form-based auth is enabled."""
    return _AUTH_TYPE == "form"


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _sign(data: bytes) -> bytes:
    return hmac.new(_SECRET_KEY, data, hashlib.sha256).digest()


def _mask_user(user: str) -> str:
    """
    One-way masked user identifier.
    Stable across restarts, not reversible.
    """
    return hashlib.sha256(f"user:{user}".encode("utf-8")).hexdigest()


def _create_session_cookie(user: str) -> str:
    """Issue a signed cookie backed by a revocable in-process session."""
    now = int(time.time())
    session_id = secrets.token_urlsafe(32)
    expires = now + _COOKIE_MAX_AGE
    with _browser_sessions_lock:
        for key, expiry in list(_browser_sessions.items()):
            if expiry <= now:
                del _browser_sessions[key]
        if len(_browser_sessions) >= _MAX_BROWSER_SESSIONS:
            del _browser_sessions[next(iter(_browser_sessions))]
        _browser_sessions[session_id] = expires
    payload = {
        "u": _mask_user(user),
        "exp": expires,
        "sid": session_id,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = _sign(raw)
    return f"{_b64encode(raw)}.{_b64encode(sig)}"


def _secure_cookie():
    return request.environ.get("wsgi.url_scheme") == "https" or os.environ.get(
        "QUASARR_SECURE_COOKIES", ""
    ).lower() in {"1", "true", "yes"}


def _invalidate_cookie():
    try:
        response.delete_cookie(
            _COOKIE_NAME,
            path="/",
            httponly=True,
            secure=_secure_cookie(),
            samesite="Lax",
        )
    except Exception:
        pass


def _verify_session_cookie(value: str, *, revoke=False) -> bool:
    """
    Verify signature, expiry, and masked user.
    On ANY failure → force logout (cookie deletion).
    """
    try:
        if not value or "." not in value:
            raise ValueError

        raw_b64, sig_b64 = value.split(".", 1)
        raw = _b64decode(raw_b64)
        sig = _b64decode(sig_b64)

        if not hmac.compare_digest(sig, _sign(raw)):
            raise ValueError

        payload = json.loads(raw.decode("utf-8"))

        if payload.get("u") != _mask_user(_AUTH_USER):
            raise ValueError

        expires = int(payload.get("exp", 0))
        with _browser_sessions_lock:
            session_id = payload["sid"]
            if expires <= time.time() or _browser_sessions.get(session_id) != expires:
                raise ValueError
            if revoke:
                del _browser_sessions[session_id]

        return True
    except Exception:
        _invalidate_cookie()
        return False


def check_basic_auth():
    """Check HTTP Basic Auth header. Returns True if valid."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(auth[6:]).decode("utf-8")
        user, passwd = decoded.split(":", 1)
        return user == _AUTH_USER and passwd == _AUTH_PASS
    except:
        return False


def check_form_auth():
    """Check session cookie. Returns True if valid."""
    cookie = request.get_cookie(_COOKIE_NAME)
    return bool(cookie and _verify_session_cookie(cookie))


def require_basic_auth():
    """Send 401 response for Basic Auth."""
    response.status = 401
    response.set_header("WWW-Authenticate", 'Basic realm="Quasarr"')
    return "Authentication required"


def is_browser_authenticated():
    """Check whether the current browser request is authenticated."""
    if not is_auth_enabled():
        return False
    if is_form_auth():
        return check_form_auth()
    return check_basic_auth()


def _mark_auth_mode(func, mode):
    setattr(func, _AUTH_MODE_ATTR, mode)
    return func


def public_endpoint(func):
    """Mark a route as public."""
    return _mark_auth_mode(func, _AUTH_MODE_PUBLIC)


def _normalize_next_url(next_url):
    """Allow only internal post-login redirects."""
    if not next_url:
        return "/"

    candidate = str(next_url).strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return "/"

    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        return "/"
    if parsed.path in {"/login", "/logout"}:
        return "/"

    normalized = parsed.path or "/"
    if parsed.query:
        normalized += f"?{parsed.query}"
    return normalized


def _render_login_page(error=None):
    """Render login form page using Quasarr styling."""
    next_url = _normalize_next_url(request.query.get("next", "/"))
    return render_login(
        next_url,
        error,
        get_version(),
        generated_password=bool(
            os.environ.get("DOCKER") and not os.environ.get("PASS")
        ),
        assets=asset_version(),
    )


def _handle_login_post():
    """Handle login form submission."""
    username = request.forms.getunicode("username", "")
    password = request.forms.getunicode("password", "")
    next_url = _normalize_next_url(request.forms.getunicode("next", "/"))

    # Only use the peer address supplied by WSGI. Untrusted forwarding
    # headers must not let clients choose a different rate limit bucket.
    address = request.environ.get("REMOTE_ADDR", "")
    valid = False
    with _login_failures_lock:
        now = time.monotonic()
        while _login_failures and _login_failures[0][0] <= now - _LOGIN_WINDOW_SECONDS:
            _login_failures.popleft()
        limited = (
            len(_login_failures) >= _LOGIN_FAILURES_TOTAL
            or sum(peer == address for _, peer in _login_failures)
            >= _LOGIN_FAILURES_PER_IP
        )
        if not limited:
            valid_user = hmac.compare_digest(username.encode(), _AUTH_USER.encode())
            valid_password = hmac.compare_digest(password.encode(), _AUTH_PASS.encode())
            valid = valid_user and valid_password
            if not valid:
                _login_failures.append((now, address))

    if limited:
        response.status = 429
        response.set_header("Retry-After", str(_LOGIN_WINDOW_SECONDS))
        return _render_login_page("Too many login attempts. Try again in a minute.")

    if valid:
        cookie = _create_session_cookie(username)
        response.set_cookie(
            _COOKIE_NAME,
            cookie,
            max_age=_COOKIE_MAX_AGE,
            path="/",
            httponly=True,
            secure=_secure_cookie(),
            samesite="Lax",
        )
        redirect(next_url)
    else:
        _invalidate_cookie()
        return _render_login_page("Invalid username or password")


def _handle_logout():
    _verify_session_cookie(request.get_cookie(_COOKIE_NAME), revoke=True)
    _invalidate_cookie()
    redirect("/login")


def show_logout_link():
    """Returns True if logout link should be shown (form auth enabled and authenticated)."""
    return is_auth_enabled() and is_form_auth() and check_form_auth()


def add_auth_routes(app):
    """Add login/logout routes to a Bottle app (for form auth only)."""
    if not is_auth_enabled():
        return

    if is_form_auth():

        @app.get("/login")
        @public_endpoint
        def login_get():
            if check_form_auth():
                redirect("/")
            return _render_login_page()

        @app.post("/login")
        @public_endpoint
        def login_post():
            return _handle_login_post()

        @app.get("/logout")
        def logout():
            return _handle_logout()


def add_auth_hook(app, whitelist=None):
    """Install the Quasarr authentication policy on a Bottle app.

    Args:
        app: Bottle application
        whitelist: List of path prefixes or suffixes to keep public
    """
    if whitelist is None:
        whitelist = []

    if any(getattr(plugin, "name", None) == "quasarr-auth" for plugin in app.plugins):
        return

    class AuthPlugin:
        name = "quasarr-auth"
        api = 2

        def __init__(self, public_whitelist):
            self.public_whitelist = tuple(public_whitelist)

        def _is_public_rule(self, rule):
            for item in self.public_whitelist:
                if rule.startswith(item) or rule.endswith(item):
                    return True
            return False

        def _get_auth_mode(self, callback, route):
            if self._is_public_rule(route.rule):
                return _AUTH_MODE_PUBLIC
            return getattr(callback, _AUTH_MODE_ATTR, _AUTH_MODE_BROWSER)

        def apply(self, callback, route):
            mode = self._get_auth_mode(callback, route)
            if mode == _AUTH_MODE_PUBLIC:
                return callback
            if mode == _AUTH_MODE_API_KEY:

                @wraps(callback)
                def api_key_wrapper(*args, **kwargs):
                    api_key = Config("API").get("key")
                    request_api_key = _get_request_api_key()
                    if not request_api_key:
                        return abort(401, "Missing API Key")
                    if not api_key or not hmac.compare_digest(
                        request_api_key.encode(), api_key.encode()
                    ):
                        return abort(403, "Invalid API Key")
                    return callback(*args, **kwargs)

                return api_key_wrapper

            @wraps(callback)
            def browser_wrapper(*args, **kwargs):
                if not is_auth_enabled():
                    return callback(*args, **kwargs)

                path = request.path.split("?")[0]

                if is_form_auth():
                    if not check_form_auth():
                        _invalidate_cookie()
                        if path == "/logout":
                            redirect("/login")
                        redirect(f"/login?next={path}")
                else:
                    if not check_basic_auth():
                        return require_basic_auth()

                return callback(*args, **kwargs)

            return browser_wrapper

    app.install(AuthPlugin(whitelist))


def _get_request_api_key():
    api_key = request.query.get("apikey") or request.forms.get("apikey")
    if api_key:
        return api_key

    api_key = request.headers.get("X-API-Key") or request.headers.get("X-Api-Key")
    if api_key:
        return api_key

    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:].strip()

    return None


def require_api_key(func):
    """Mark a route to require the Quasarr API key."""
    return _mark_auth_mode(func, _AUTH_MODE_API_KEY)


def require_browser_auth(func):
    """Mark a route to require browser authentication."""
    return _mark_auth_mode(func, _AUTH_MODE_BROWSER)


def audit_route_auth_modes(app, api_key_prefixes=None, public_whitelist=None):
    """Fail fast if protected route groups are not explicitly API-key guarded."""
    if api_key_prefixes is None:
        api_key_prefixes = ()
    if public_whitelist is None:
        public_whitelist = ()

    violations = []
    for route in app.routes:
        rule = route.rule

        is_public = any(
            rule.startswith(item) or rule.endswith(item) for item in public_whitelist
        )
        mode = (
            _AUTH_MODE_PUBLIC
            if is_public
            else getattr(route.callback, _AUTH_MODE_ATTR, _AUTH_MODE_BROWSER)
        )

        if any(rule.startswith(prefix) for prefix in api_key_prefixes):
            if mode != _AUTH_MODE_API_KEY:
                violations.append(f"{route.method} {rule} -> {mode}")

    if violations:
        joined = ", ".join(sorted(violations))
        raise RuntimeError(f"Auth policy violation: {joined}")
