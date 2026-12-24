# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import base64
import json
import pickle
import time
import urllib.parse

import requests
from bs4 import BeautifulSoup
from requests.exceptions import RequestException, Timeout

from quasarr.constants import SESSION_MAX_AGE_SECONDS, SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.i18n import LogMessage, translate
from quasarr.providers.hostname_issues import (
    BrowserBusyError,
    SiteUnreachableError,
    clear_hostname_issue,
    mark_hostname_issue,
)
from quasarr.providers.log import debug, info, trace
from quasarr.providers.solver_transport import embedded_solver_url, solver_request
from quasarr.providers.utils import is_browser_solver_available, is_site_usable
from quasarr.providers.version import get_client_user_agent


class SkippedSiteError(Exception):
    """Raised when a site is skipped due to missing credentials or login being skipped."""

    pass


class BrowserSolverNotAvailableError(Exception):
    """Raised when the browser is required but not available."""

    pass


hostname = "al"


def create_and_persist_session(shared_state):
    # AL requires the browser - check availability first
    if not is_browser_solver_available(shared_state):
        info(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use this site."
            )
        )
        mark_hostname_issue(
            hostname, "session", LogMessage("Browser required but unavailable")
        )
        return None

    cfg = shared_state.values["config"]("Hostnames")
    host = cfg.get(hostname)
    credentials_cfg = shared_state.values["config"](hostname.upper())
    user = credentials_cfg.get("user")
    pw = credentials_cfg.get("password")

    browser_solver_url = embedded_solver_url()

    sess = requests.Session()

    # Prime cookies via the browser
    try:
        debug(translate("Priming session via the browser..."))
        fs_headers = {
            "Content-Type": "application/json",
            "User-Agent": get_client_user_agent(),
        }
        fs_payload = {
            "cmd": "request.get",
            "url": f"https://www.{host}/",
            "maxTimeout": SESSION_REQUEST_TIMEOUT_SECONDS * 1000,
        }

        try:
            fs_resp = solver_request(
                browser_solver_url,
                headers=fs_headers,
                json=fs_payload,
                timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
            )
            fs_resp.raise_for_status()
        except Timeout as e:
            info(translate("Browser request timed out"))
            mark_hostname_issue(hostname, "session", e)
            return None
        except RequestException as e:
            # This covers HTTP errors and connection issues *other than* timeout
            info(translate("Browser server error: {e}", e=e))
            mark_hostname_issue(hostname, "session", e)
            return None

        fs_json = fs_resp.json()
        # Check if the browser actually solved the challenge
        if fs_json.get("status") != "ok" or "solution" not in fs_json:
            info(translate("The browser did not return a valid solution"))
            mark_hostname_issue(
                hostname,
                "session",
                SiteUnreachableError("The browser did not return a valid solution"),
            )
            return None

        solution = fs_json["solution"]
        # store the browser's UA into our requests.Session
        fl_ua = solution.get("userAgent")
        if fl_ua:
            sess.headers.update({"User-Agent": fl_ua})

        # Extract any cookies returned by the browser and add them into our session
        for ck in solution.get("cookies", []):
            name = ck.get("name")
            value = ck.get("value")
            domain = ck.get("domain")
            path = ck.get("path", "/")
            # Set cookie on the session (ignoring expires/secure/httpOnly)
            sess.cookies.set(name, value, domain=domain, path=path)

    except Exception as e:
        debug(translate("Could not prime session via the browser: {e}", e=e))
        mark_hostname_issue(hostname, "session", e)
        return None

    if user and pw:
        data = {"identity": user, "password": pw, "remember": "1"}
        encoded_data = urllib.parse.urlencode(data)

        login_headers = {"Content-Type": "application/x-www-form-urlencoded"}

        r = sess.post(
            f"https://www.{host}/auth/signin",
            data=encoded_data,
            headers=login_headers,
            timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
        )

        if r.status_code != 200 or "invalid" in r.text.lower():
            info(
                translate(
                    "Login failed: {status_code} - {text}",
                    status_code=r.status_code,
                    text=r.text,
                )
            )
            mark_hostname_issue(hostname, "session", LogMessage("Login failed"))
            return None
        info(translate("Login successful"))
    else:
        info(translate("Missing credentials - skipping login"))
        mark_hostname_issue(hostname, "session", LogMessage("Missing credentials"))
        return None

    _persist_session_to_db(shared_state, sess)
    clear_hostname_issue(hostname)
    return sess


def retrieve_and_validate_session(shared_state):
    if not is_site_usable(shared_state, hostname):
        return None

    # AL requires the browser - check availability
    if not is_browser_solver_available(shared_state):
        info(translate("Browser unavailable"))
        mark_hostname_issue(hostname, "session", LogMessage("Browser required"))
        return None

    db = shared_state.values["database"]("sessions")
    stored = db.retrieve(hostname)
    if not stored:
        return create_and_persist_session(shared_state)

    try:
        # Try to parse as JSON (new format with timestamp)
        session_data = json.loads(stored)
        token = session_data.get("token")
        created_at = session_data.get("created_at", 0)

        # Check if session is older than 24 hours
        age = time.time() - created_at
        if age > SESSION_MAX_AGE_SECONDS:
            debug(
                translate("Session expired (age: {value:.1f} hours)", value=age / 3600)
            )
            invalidate_session(shared_state)
            return create_and_persist_session(shared_state)
        else:
            trace(translate("Session valid (age: {value:.1f} hours)", value=age / 3600))
    except (json.JSONDecodeError, TypeError):
        # Stored session is not in the current JSON envelope. Recreate it.
        debug(translate("Stored session format is invalid, recreating"))
        invalidate_session(shared_state)
        return create_and_persist_session(shared_state)

    try:
        blob = base64.b64decode(token.encode("utf-8"))
        sess = pickle.loads(blob)
        if not isinstance(sess, requests.Session):
            raise ValueError("Not a Session")
    except Exception as e:
        debug(translate("Session load failed: {e}", e=e))
        return create_and_persist_session(shared_state)

    return sess


def invalidate_session(shared_state):
    db = shared_state.values["database"]("sessions")
    db.delete(hostname)
    debug(translate("Session marked as invalid!"))


def _persist_session_to_db(shared_state, sess):
    """
    Serialize & store the given requests.Session into the database under `hostname`.
    Includes creation timestamp for expiration checking.
    """
    blob = pickle.dumps(sess)
    token = base64.b64encode(blob).decode("utf-8")
    session_data = json.dumps({"token": token, "created_at": time.time()})
    shared_state.values["database"]("sessions").update_store(hostname, session_data)


def _load_session_cookies_for_browser_solver(sess):
    """
    Convert a requests.Session's cookies into a browser-style list of dicts.
    """
    cookie_list = []
    for ck in sess.cookies:
        cookie_list.append(
            {
                "name": ck.name,
                "value": ck.value,
                "domain": ck.domain,
                "path": ck.path or "/",
            }
        )
    return cookie_list


def unwrap_browser_solver_body(raw_text: str) -> str:
    """
    Use BeautifulSoup to remove any HTML tags and return the raw text.
    If raw_text is:
        <html><body>{"foo":123}</body></html>
    or:
        <html><body><pre>[...array...]</pre></body></html>
    or even just:
        {"foo":123}
    this will return the inner JSON string in all cases.
    """
    soup = BeautifulSoup(raw_text, "html.parser")
    text = soup.get_text().strip()
    return text


def fetch_via_browser_solver(
    shared_state,
    method: str,
    target_url: str,
    post_data: dict = None,
    timeout: int | None = None,
    session_id: str | None = None,
    request_headers: dict | None = None,
):
    """
    Load (or recreate) the requests.Session from DB.
    Package its cookies into a browser payload.
    Ask the browser to do a request.get or request.post on target_url.
    Replace the Session's cookies with the browser's new cookies.
    Re-persist the updated session to the DB.
    Return a dict with "status_code", "headers", "json" (parsed - if available), "text" and "cookies".

    - method: "GET" or "POST"
    - post_data: dict of form-fields if method=="POST"
    - timeout: seconds (the browser's internal maxTimeout = timeout*1000 ms)
    - session_id: optional browser session to reuse for stateful flows
    - request_headers: optional headers for the browser request
    """
    if timeout is None:
        timeout = SESSION_REQUEST_TIMEOUT_SECONDS

    # Check if the browser is available
    if not is_browser_solver_available(shared_state):
        info(
            translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use it."
            )
        )
        return {
            "status_code": None,
            "headers": {},
            "json": None,
            "text": "",
            "cookies": [],
            "error": translate(
                "The browser is unavailable. Run the official Quasarr Docker image to use this site."
            ),
        }

    browser_solver_url = embedded_solver_url()

    sess = retrieve_and_validate_session(shared_state)
    if not sess:
        debug(translate("Site not usable (login skipped or no credentials)."))
        return {
            "status_code": None,
            "headers": {},
            "json": None,
            "text": "",
            "cookies": [],
            "error": f"Site '{hostname}' is not usable (login skipped or no credentials)",
        }

    cmd = "request.get" if method.upper() == "GET" else "request.post"
    fs_payload = {
        "cmd": cmd,
        "url": target_url,
        "maxTimeout": timeout * 1000,
        # Inject every cookie from our Python session into the browser
        "cookies": _load_session_cookies_for_browser_solver(sess),
    }
    if session_id:
        fs_payload["session"] = session_id
    if request_headers:
        fs_payload["headers"] = request_headers

    if method.upper() == "POST":
        # The browser expects postData as urlencoded string
        encoded = urllib.parse.urlencode(post_data or {})
        fs_payload["postData"] = encoded

    # Send the JSON request to the browser
    fs_headers = {
        "Content-Type": "application/json",
        "User-Agent": get_client_user_agent(),
    }
    try:
        resp = solver_request(
            browser_solver_url,
            headers=fs_headers,
            json=fs_payload,
            timeout=timeout + 10,
        )
    except requests.exceptions.RequestException as e:
        info(translate("Could not reach the browser: {e}", e=e))
        mark_hostname_issue(
            hostname,
            "session",
            e
            if isinstance(e, BrowserBusyError)
            else SiteUnreachableError(translate("Browser error: {e}", e=e)),
        )
        return {
            "status_code": None,
            "headers": {},
            "json": None,
            "text": "",
            "cookies": [],
            "error": translate("Browser request failed: {e}", e=e),
        }
    except Exception as e:
        raise RuntimeError(f"Could not reach the browser: {e}") from e

    if resp.status_code >= 400:
        mark_hostname_issue(
            hostname,
            "session",
            requests.HTTPError(f"Request failed: {resp.status_code}", response=resp),
        )
        raise RuntimeError(f"Request failed: {resp.status_code}")

    fs_json = resp.json()
    if fs_json.get("status") != "ok" or "solution" not in fs_json:
        raise RuntimeError(
            f"The browser did not return a valid solution: {fs_json.get('message', '<no message>')}"
        )

    solution = fs_json["solution"]
    user_agent = solution.get("userAgent")
    if user_agent:
        sess.headers.update({"User-Agent": user_agent})

    # Extract the raw HTML/JSON body that the browser fetched
    raw_body = solution.get("response", "")
    # Get raw body as text, since it might contain JSON
    unwrapped = unwrap_browser_solver_body(raw_body)

    # Attempt to parse it as JSON
    try:
        parsed_json = json.loads(unwrapped)
    except ValueError:
        parsed_json = None

    # Replace our requests.Session cookies with whatever the browser solved
    sess.cookies.clear()
    for ck in solution.get("cookies", []):
        sess.cookies.set(
            ck.get("name"),
            ck.get("value"),
            domain=ck.get("domain"),
            path=ck.get("path", "/"),
        )

    # Persist the updated Session back into your DB
    _persist_session_to_db(shared_state, sess)

    # Return a small dict containing status, headers, parsed JSON, and cookie list
    return {
        "status_code": solution.get("status"),
        "headers": solution.get("headers", {}),
        "json": parsed_json,
        "text": raw_body,
        "cookies": solution.get("cookies", []),
    }


def fetch_via_requests_session(
    shared_state,
    method: str,
    target_url: str,
    post_data: dict = None,
    timeout: int | None = None,
    year: int = None,
    request_headers: dict | None = None,
):
    """
    - method: "GET" or "POST"
    - post_data: for POST only (will be sent as form-data unless you explicitly JSON-encode)
    - timeout: seconds
    """
    if timeout is None:
        timeout = SESSION_REQUEST_TIMEOUT_SECONDS

    sess = retrieve_and_validate_session(shared_state)
    if not sess:
        raise SkippedSiteError(
            f"Site '{hostname}' not usable (login skipped or no credentials)"
        )

    if year:
        sess.cookies["filter"] = f'{{"year":{{"from":{year},"to":{year}}}}}'
        trace(translate("Added year filter cookie for year {year}", year=year))
    elif "filter" in sess.cookies:
        del sess.cookies["filter"]
        trace(translate("Removed year filter cookie"))

    # Execute request
    headers = dict(sess.headers)
    if request_headers:
        headers.update(request_headers)

    if method.upper() == "GET":
        r = sess.get(target_url, headers=headers, timeout=timeout)
    else:  # POST
        r = sess.post(target_url, data=post_data, headers=headers, timeout=timeout)

    r.raise_for_status()

    # Re-persist cookies, since the site might have modified them during the request
    _persist_session_to_db(shared_state, sess)

    return r
