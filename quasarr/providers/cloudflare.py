# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import threading
import time
import urllib.parse
import uuid

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
    SESSION_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.i18n import translate
from quasarr.providers.hostname_issues import BrowserBusyError, SiteUnreachableError
from quasarr.providers.log import debug, warn
from quasarr.providers.solver_transport import embedded_solver_url, solver_request
from quasarr.providers.utils import is_browser_solver_available
from quasarr.providers.version import get_client_user_agent

_CLOUDFLARE_GATE_TTL_SECONDS = 24 * 60 * 60
_cloudflare_gate_expires_at = {}
_cloudflare_gate_lock = threading.Lock()

_SESSION_CLEANUP_MAX_SECONDS = 600
_SESSION_CLEANUP_INITIAL_DELAY_SECONDS = 1
_SESSION_CLEANUP_MAX_DELAY_SECONDS = 30
_session_cleanup_condition = threading.Condition()
_session_cleanup_pending = {}
_session_cleanup_worker_running = False


def _browser_solver_headers():
    return {
        "Content-Type": "application/json",
        "User-Agent": get_client_user_agent(),
    }


class BrowserSolverError(SiteUnreachableError, requests.RequestException, RuntimeError):
    """The browser did not answer or did not solve in time.

    Also a RequestException and a RuntimeError, which callers already catch.
    """


def _schedule_session_cleanup(browser_solver_url, session_id, *, observed=False):
    """Queue a session for bounded asynchronous cleanup."""
    if not browser_solver_url or not session_id:
        return

    global _session_cleanup_worker_running
    now = time.monotonic()
    key = (browser_solver_url, session_id)
    with _session_cleanup_condition:
        _session_cleanup_pending.setdefault(
            key,
            {
                "next_attempt": now + _SESSION_CLEANUP_INITIAL_DELAY_SECONDS,
                "deadline": now + _SESSION_CLEANUP_MAX_SECONDS,
                "delay": _SESSION_CLEANUP_INITIAL_DELAY_SECONDS,
                "observed": observed,
                "needs_list": True,
            },
        )
        if not _session_cleanup_worker_running:
            _session_cleanup_worker_running = True
            worker = threading.Thread(
                target=_session_cleanup_worker,
                name="browser-solver-session-cleanup",
                daemon=True,
            )
            try:
                worker.start()
            except Exception:
                _session_cleanup_worker_running = False
                _session_cleanup_pending.pop(key, None)
                warn(
                    translate(
                        "Could not start browser session cleanup: {session_id}",
                        session_id=session_id,
                    )
                )
        _session_cleanup_condition.notify()


def _session_cleanup_worker():
    global _session_cleanup_worker_running
    endpoint_last_served = {}
    served = 0
    while True:
        with _session_cleanup_condition:
            if not _session_cleanup_pending:
                _session_cleanup_worker_running = False
                return
            now = time.monotonic()
            ready = [
                entry
                for entry in _session_cleanup_pending.items()
                if entry[1]["next_attempt"] <= now
            ]
            if not ready:
                next_attempt = min(
                    item["next_attempt"] for item in _session_cleanup_pending.values()
                )
                _session_cleanup_condition.wait(next_attempt - now)
                continue
            # True round-robin: serve the ready endpoint that waited longest, so
            # no backlog can postpone a newly configured endpoint's first listing.
            key, item = min(
                ready,
                key=lambda entry: (
                    endpoint_last_served.get(entry[0][0], 0),
                    entry[1]["next_attempt"],
                ),
            )
            url, session_id = key
            served += 1
            endpoint_last_served[url] = served

        now = time.monotonic()
        remaining = item["deadline"] - now
        if remaining <= 0:
            with _session_cleanup_condition:
                _session_cleanup_pending.pop(key, None)
            warn(
                translate(
                    "Timed out cleaning up browser session: {session_id}",
                    session_id=session_id,
                )
            )
            continue

        try:
            if item["needs_list"]:
                response = solver_request(
                    url,
                    json={"cmd": "sessions.list"},
                    headers=_browser_solver_headers(),
                    timeout=min(SESSION_REQUEST_TIMEOUT_SECONDS, remaining),
                )
                response.raise_for_status()
                data = response.json()
                sessions = data.get("sessions")
                if data.get("status") != "ok" or not isinstance(sessions, list):
                    raise RuntimeError("Browser rejected sessions.list")
                now = time.monotonic()
                with _session_cleanup_condition:
                    same_endpoint = [
                        (pending_key, pending_item)
                        for pending_key, pending_item in _session_cleanup_pending.items()
                        if pending_key[0] == url
                    ]
                    for pending_key, pending_item in same_endpoint:
                        pending_session_id = pending_key[1]
                        if pending_session_id in sessions:
                            pending_item["observed"] = True
                            pending_item["needs_list"] = False
                            pending_item["next_attempt"] = min(
                                pending_item["next_attempt"], now
                            )
                        elif pending_item["observed"]:
                            _session_cleanup_pending.pop(pending_key, None)
                        else:
                            pending_item["delay"] = min(
                                pending_item["delay"] * 2,
                                _SESSION_CLEANUP_MAX_DELAY_SECONDS,
                            )
                            pending_item["next_attempt"] = min(
                                now + pending_item["delay"], pending_item["deadline"]
                            )
                continue

            remaining = item["deadline"] - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Browser session cleanup deadline reached")
            with _session_cleanup_condition:
                item["needs_list"] = True
                pending_count = len(_session_cleanup_pending)
            destroy_timeout = min(
                SESSION_REQUEST_TIMEOUT_SECONDS,
                remaining / (pending_count + 1),
            )
            response = solver_request(
                url,
                json={"cmd": "sessions.destroy", "session": session_id},
                headers=_browser_solver_headers(),
                timeout=destroy_timeout,
            )
            response.raise_for_status()
            if response.json().get("status") != "ok":
                raise RuntimeError("Browser rejected sessions.destroy")
        except Exception:
            with _session_cleanup_condition:
                pending = _session_cleanup_pending.get(key)
                if pending is None:
                    continue
                pending["delay"] = min(
                    pending["delay"] * 2, _SESSION_CLEANUP_MAX_DELAY_SECONDS
                )
                pending["next_attempt"] = min(
                    time.monotonic() + pending["delay"], pending["deadline"]
                )
                _session_cleanup_condition.notify()
        else:
            with _session_cleanup_condition:
                _session_cleanup_pending.pop(key, None)


def _cloudflare_gate_key(url):
    return urllib.parse.urlparse(url).netloc.casefold()


def _is_cloudflare_gated(url):
    key = _cloudflare_gate_key(url)
    if not key:
        return False

    now = time.monotonic()
    with _cloudflare_gate_lock:
        expires_at = _cloudflare_gate_expires_at.get(key)
        if expires_at is None:
            return False
        if expires_at <= now:
            _cloudflare_gate_expires_at.pop(key, None)
            return False
        return True


def _mark_cloudflare_gated(url):
    """Remember a challenged netloc and return True only for first detection."""
    key = _cloudflare_gate_key(url)
    if not key:
        return True

    now = time.monotonic()
    with _cloudflare_gate_lock:
        expires_at = _cloudflare_gate_expires_at.get(key)
        if expires_at is not None and expires_at > now:
            return False
        _cloudflare_gate_expires_at[key] = now + _CLOUDFLARE_GATE_TTL_SECONDS
        return True


def _clear_cloudflare_gate_cache():
    """Clear process-local gate state for hermetic tests."""
    with _cloudflare_gate_lock:
        _cloudflare_gate_expires_at.clear()


def is_cloudflare_challenge(html: str, *, include_passive_markers: bool = True) -> bool:
    """Return whether HTML presents a Cloudflare challenge."""
    soup = BeautifulSoup(html, "html.parser")

    # Check <title>
    title = (soup.title.string or "").strip().lower() if soup.title else ""
    if "just a moment" in title or "attention required" in title:
        return True

    # Check known Cloudflare elements
    if soup.find(id="challenge-form"):
        return True
    if soup.find("div", {"class": "cf-browser-verification"}):
        return True
    if soup.find("div", {"id": "cf-challenge-running"}):
        return True

    # Solved pages may retain this platform script.
    if include_passive_markers:
        for script in soup.find_all("script", src=True):
            if "cdn-cgi/challenge-platform" in script["src"]:
                return True

    # Solved pages may also retain these passive markers.
    if include_passive_markers and (
        "data-cf-beacon" in html or "<!-- cloudflare -->" in html.lower()
    ):
        return True

    return False


class LazyBrowserSolverSession:
    """Lazily create and reuse one browser session for an operation."""

    def __init__(self, shared_state):
        self.shared_state = shared_state
        self.session_id = None

    def get(
        self,
        url,
        headers,
        timeout,
        request_get=requests.get,
        document_start_js=None,
        execute_js=None,
    ):
        if not _is_cloudflare_gated(url):
            response = request_get(url, headers=headers, timeout=timeout)
            if response.status_code != 403 and not is_cloudflare_challenge(
                response.text
            ):
                return response

            if _mark_cloudflare_gated(url):
                debug(
                    translate(
                        "Detected Cloudflare protection. Routing this host through the browser for 24 hours."
                    )
                )

        if not is_browser_solver_available(self.shared_state):
            raise requests.RequestException(
                translate(
                    "Cloudflare protection detected but the browser is unavailable. Run the official Quasarr Docker image to access this site."
                )
            )

        if self.session_id is None:
            requested_session_id = str(uuid.uuid4())
            self.session_id = browser_solver_create_session(
                self.shared_state, requested_session_id
            )
            if not self.session_id:
                raise BrowserSolverError(
                    translate("Could not create a browser session.")
                )

        # Browser solves can take longer than a plain search request. Keep the
        # caller's HTTP budget for the initial request, but never give an
        # actual browser solve less than the existing session budget.
        solver_timeout = max(timeout, SESSION_REQUEST_TIMEOUT_SECONDS)
        # Only forward the SponsorsHelper JS extras when a caller asked for them,
        # so existing call sites (and their test doubles) keep the original signature.
        extra_js = {}
        if document_start_js:
            extra_js["document_start_js"] = document_start_js
        if execute_js:
            extra_js["execute_js"] = execute_js
        response = browser_solver_get(
            self.shared_state,
            url,
            timeout=solver_timeout,
            session_id=self.session_id,
            **extra_js,
        )
        if (
            response is None
            or response.status_code == 403
            or is_cloudflare_challenge(response.text, include_passive_markers=False)
        ):
            raise requests.RequestException(
                translate("Could not bypass Cloudflare protection with the browser!")
            )
        if user_agent := self.shared_state.values.get("user_agent"):
            headers["User-Agent"] = user_agent
        return response

    def close(self):
        if self.session_id is None:
            return
        try:
            browser_solver_destroy_session(self.shared_state, self.session_id)
        finally:
            self.session_id = None


def update_session_via_browser_solver(
    info,
    shared_state,
    sess,
    target_url: str,
    timeout: int | None = None,
):
    if timeout is None:
        timeout = DOWNLOAD_REQUEST_TIMEOUT_SECONDS

    # Check if the browser is available
    if not is_browser_solver_available(shared_state):
        info(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to bypass Cloudflare protection."
            )
        )
        return False

    browser_solver_url = embedded_solver_url()
    if not browser_solver_url:
        info(
            translate(
                "Cannot proceed without the browser. Run the official Quasarr Docker image to use it!"
            )
        )
        return False

    fs_payload = {
        "cmd": "request.get",
        "url": target_url,
        "maxTimeout": timeout * 1000,
    }

    # Send the JSON request to the browser
    fs_headers = _browser_solver_headers()
    try:
        resp = solver_request(
            browser_solver_url,
            headers=fs_headers,
            json=fs_payload,
            timeout=timeout + 10,
        )
        resp.raise_for_status()
    except BrowserBusyError:
        raise
    except requests.exceptions.RequestException as e:
        info(translate("Could not reach the browser: {e}", e=e))
        return {
            "status_code": None,
            "headers": {},
            "json": None,
            "text": "",
            "cookies": [],
            "error": translate("Browser request failed: {e}", e=e),
        }
    except Exception as e:
        raise BrowserSolverError(f"Could not reach the browser: {e}") from e

    fs_json = resp.json()
    if fs_json.get("status") != "ok" or "solution" not in fs_json:
        raise BrowserSolverError(
            f"The browser did not return a valid solution: {fs_json.get('message', '<no message>')}"
        )

    solution = fs_json["solution"]

    # Replace our requests.Session cookies with whatever the browser solved
    sess.cookies.clear()
    for ck in solution.get("cookies", []):
        sess.cookies.set(
            ck.get("name"),
            ck.get("value"),
            domain=ck.get("domain"),
            path=ck.get("path", "/"),
        )
    return {"session": sess, "user_agent": solution.get("userAgent", None)}


def ensure_session_cf_bypassed(
    info,
    shared_state,
    session,
    url,
    headers,
    timeout: int | None = None,
):
    """
    Performs a GET and, if a Cloudflare challenge or 403 is present, tries the browser.
    Returns tuple: (session, headers, response) or (None, None, None) on failure.
    """
    if timeout is None:
        timeout = DOWNLOAD_REQUEST_TIMEOUT_SECONDS

    try:
        resp = session.get(url, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        info(translate("Initial GET failed: {e}", e=e))
        return None, None, None

    # If page is protected, try the browser
    if resp.status_code == 403 or is_cloudflare_challenge(resp.text):
        # Check if the browser is available before attempting bypass
        if not is_browser_solver_available(shared_state):
            info(
                translate(
                    "Cloudflare protection detected but the browser is unavailable. Run the official Quasarr Docker image to access this site."
                )
            )
            return None, None, None

        debug(
            translate(
                "Encountered Cloudflare protection. Solving challenge with the browser..."
            )
        )
        browser_solver_result = update_session_via_browser_solver(
            info, shared_state, session, url, timeout=timeout
        )
        if not browser_solver_result:
            info(translate("The browser did not return a result."))
            return None, None, None

        # update session and possibly user-agent
        session = browser_solver_result.get("session", session)
        user_agent = browser_solver_result.get("user_agent")
        if user_agent and user_agent != shared_state.values.get("user_agent"):
            info(
                translate(
                    "Updating User-Agent from browser solution: {user_agent}",
                    user_agent=user_agent,
                )
            )
            shared_state.update("user_agent", user_agent)
            headers = {"User-Agent": shared_state.values["user_agent"]}

        # re-fetch using the new session/headers
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            info(translate("GET after browser failed: {e}", e=e))
            return None, None, None

        if resp.status_code == 403 or is_cloudflare_challenge(resp.text):
            info(translate("Could not bypass Cloudflare protection with the browser!"))
            return None, None, None

    return session, headers, resp


class BrowserSolverResponse:
    """
    Minimal Response-like object so it behaves like requests.Response.
    """

    def __init__(
        self, url, status_code, headers, text, execute_js_result=None, cookies=None
    ):
        self.url = url
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text or ""
        self.content = self.text.encode("utf-8")
        # SponsorsHelper: result string of an optional executeJs snippet, or None
        # when none was requested / the browser build does not support it.
        self.execute_js_result = execute_js_result

        if cookies is not None:
            self.cookies = cookies
        else:
            self.cookies = requests.cookies.RequestsCookieJar()

    def raise_for_status(self):
        if 400 <= self.status_code:
            raise requests.HTTPError(
                f"{self.status_code} Error at {self.url}", response=self
            )

    def json(self):
        try:
            return json.loads(self.text)
        except json.JSONDecodeError:
            pre = BeautifulSoup(self.text, "html.parser").find("pre")
            if pre is None:
                raise
            return json.loads(pre.get_text())


def _browser_command_result(response):
    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("status") == "error":
            message = body.get("message")
            if isinstance(message, str) and message.strip():
                raise BrowserSolverError(
                    translate("Browser error: {e}", e=message)
                ) from error
        raise BrowserSolverError(
            translate("Browser error: {e}", e=f"HTTP {response.status_code}")
        ) from error

    body = response.json()
    if body.get("status") != "ok":
        raise BrowserSolverError(translate("Browser error: {e}", e=body.get("message")))
    return body


def browser_solver_get(
    shared_state,
    url,
    timeout=None,
    session_id=None,
    document_start_js=None,
    execute_js=None,
):
    """
    Core function for performing a GET request via the browser only.
    Used internally by LazyBrowserSolverSession.get()

    ``document_start_js`` / ``execute_js`` are SponsorsHelper extras: JS run at
    document start on every (redirect) document, and JS run once on the solved page
    whose string result is returned as ``BrowserSolverResponse.execute_js_result``.
    Browser builds without support simply ignore them.

    Returns None if the browser is not available.
    """
    # Check if the browser is available
    if not is_browser_solver_available(shared_state):
        raise RuntimeError(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use this site."
            )
        )

    if timeout is None:
        timeout = DOWNLOAD_REQUEST_TIMEOUT_SECONDS

    browser_solver_url = embedded_solver_url()
    if not browser_solver_url:
        raise RuntimeError(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use this site."
            )
        )

    payload = {"cmd": "request.get", "url": url, "maxTimeout": timeout * 1000}
    if session_id:
        payload["session"] = session_id
    if document_start_js:
        payload["documentStartJs"] = document_start_js
    if execute_js:
        payload["executeJs"] = execute_js

    try:
        resp = solver_request(
            browser_solver_url,
            json=payload,
            headers=_browser_solver_headers(),
            timeout=timeout + 10,
        )
    except BrowserBusyError:
        raise
    except Exception as e:
        raise BrowserSolverError(
            translate("Could not reach the browser: {e}", e=e)
        ) from e

    data = _browser_command_result(resp)

    solution = data.get("solution", {})
    html = solution.get("response", "")
    status_code = solution.get("status", 200)
    url = solution.get("url", url)

    # headers → convert list-of-keyvals to dict
    fs_headers = {h["name"]: h["value"] for h in solution.get("headers", [])}

    # Update global UA if provided
    user_agent = solution.get("userAgent")
    if user_agent and user_agent != shared_state.values.get("user_agent"):
        shared_state.update("user_agent", user_agent)

    cookies = requests.cookies.RequestsCookieJar()
    for ck in solution.get("cookies", []):
        cookies.set(
            ck.get("name"),
            ck.get("value"),
            domain=ck.get("domain"),
            path=ck.get("path", "/"),
        )

    return BrowserSolverResponse(
        url=url,
        status_code=status_code,
        headers=fs_headers,
        text=html,
        execute_js_result=solution.get("executeJsResult"),
        cookies=cookies,
    )


def browser_solver_post(
    shared_state,
    url,
    data=None,
    headers=None,
    timeout=None,
    session_id=None,
):
    """
    Core function for performing a POST request via the browser only.
    """
    if not is_browser_solver_available(shared_state):
        raise RuntimeError(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use this site."
            )
        )

    if timeout is None:
        timeout = DOWNLOAD_REQUEST_TIMEOUT_SECONDS

    browser_solver_url = embedded_solver_url()
    if not browser_solver_url:
        raise RuntimeError(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use this site."
            )
        )

    if isinstance(data, dict):
        post_data = urllib.parse.urlencode(data)
    else:
        post_data = data or ""

    payload = {
        "cmd": "request.post",
        "url": url,
        "postData": post_data,
        "maxTimeout": timeout * 1000,
    }
    if session_id:
        payload["session"] = session_id

    if headers:
        payload["headers"] = headers

    try:
        resp = solver_request(
            browser_solver_url,
            json=payload,
            headers=_browser_solver_headers(),
            timeout=timeout + 10,
        )
    except BrowserBusyError:
        raise
    except Exception as e:
        raise BrowserSolverError(
            translate("Could not reach the browser: {e}", e=e)
        ) from e

    data = _browser_command_result(resp)

    solution = data.get("solution", {})
    html = solution.get("response", "")
    status_code = solution.get("status", 200)
    url = solution.get("url", url)

    fs_headers = {h["name"]: h["value"] for h in solution.get("headers", [])}

    user_agent = solution.get("userAgent")
    if user_agent and user_agent != shared_state.values.get("user_agent"):
        shared_state.update("user_agent", user_agent)

    return BrowserSolverResponse(
        url=url, status_code=status_code, headers=fs_headers, text=html
    )


def browser_solver_create_session(shared_state, session_id=None):
    if not is_browser_solver_available(shared_state):
        return None

    browser_solver_url = embedded_solver_url()
    session_id = session_id or str(uuid.uuid4())
    payload = {"cmd": "sessions.create", "session": session_id}

    try:
        resp = solver_request(
            browser_solver_url,
            json=payload,
            headers=_browser_solver_headers(),
            timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        data = resp.json()
        created_session_id = data.get("session")
        if data.get("status") == "ok" and created_session_id:
            return created_session_id
    except BrowserBusyError:
        # turned away before a browser started, so there is nothing to clean up
        raise
    except Exception:
        _schedule_session_cleanup(browser_solver_url, session_id)
        return None
    _schedule_session_cleanup(browser_solver_url, session_id)
    return None


def browser_solver_destroy_session(shared_state, session_id):
    if not is_browser_solver_available(shared_state):
        return

    browser_solver_url = embedded_solver_url()
    payload = {"cmd": "sessions.destroy", "session": session_id}

    try:
        response = solver_request(
            browser_solver_url,
            json=payload,
            headers=_browser_solver_headers(),
            timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        if response.json().get("status") == "ok":
            return
    except Exception:
        # callers close their session on the way out, often while handling an error
        pass
    _schedule_session_cleanup(browser_solver_url, session_id, observed=True)
