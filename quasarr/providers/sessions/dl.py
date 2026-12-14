# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import base64
import pickle

import requests
from bs4 import BeautifulSoup

from quasarr.constants import SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.i18n import LogMessage, translate
from quasarr.providers.hostname_issues import clear_hostname_issue, mark_hostname_issue
from quasarr.providers.log import debug, info
from quasarr.providers.utils import is_site_usable


class SkippedSiteError(Exception):
    """Raised when a site is skipped due to missing credentials or login being skipped."""

    pass


hostname = "dl"


def create_and_persist_session(shared_state):
    """
    Create and persist a session using user and password.

    Args:
        shared_state: Shared state object

    Returns:
        requests.Session or None
    """
    cfg = shared_state.values["config"]("Hostnames")
    host = cfg.get(hostname)
    credentials_cfg = shared_state.values["config"](hostname.upper())

    user = credentials_cfg.get("user")
    password = credentials_cfg.get("password")

    if not user or not password:
        info(translate("Missing credentials - user and password are required"))
        mark_hostname_issue(hostname, "session", LogMessage("Missing credentials"))
        return None

    sess = requests.Session()

    # Set user agent
    ua = shared_state.values["user_agent"]
    sess.headers.update({"User-Agent": ua})

    try:
        # Step 1: Get login page to retrieve CSRF token
        login_page_url = f"https://www.{host}/login/"
        login_r = sess.get(login_page_url, timeout=SESSION_REQUEST_TIMEOUT_SECONDS)

        login_r.raise_for_status()

        # Extract CSRF token from login form
        soup = BeautifulSoup(login_r.text, "html.parser")
        csrf_input = soup.find("input", {"name": "_xfToken"})

        if not csrf_input or not csrf_input.get("value"):
            info(translate("Could not find CSRF token on login page"))
            mark_hostname_issue(
                hostname, "session", LogMessage("Could not find CSRF token")
            )
            return None

        csrf_token = csrf_input["value"]

        # Step 2: Submit login form
        login_data = {
            "login": user,
            "password": password,
            "_xfToken": csrf_token,
            "remember": "1",
            "_xfRedirect": f"https://www.{host}/",
        }

        login_url = f"https://www.{host}/login/login"
        submit_r = sess.post(
            login_url, data=login_data, timeout=SESSION_REQUEST_TIMEOUT_SECONDS
        )
        submit_r.raise_for_status()

        # Step 3: Verify login success
        # Check if we're logged in by accessing the main page
        verify_r = sess.get(
            f"https://www.{host}/", timeout=SESSION_REQUEST_TIMEOUT_SECONDS
        )
        verify_r.raise_for_status()

        if 'data-logged-in="true"' not in verify_r.text:
            info(
                translate(
                    "Login verification failed - invalid credentials or login failed"
                )
            )
            mark_hostname_issue(
                hostname, "session", LogMessage("Login verification failed")
            )
            return None

        info(translate("Session successfully created using user/password"))
    except Exception as e:
        info(translate("Failed to create session - {e}", e=e))
        mark_hostname_issue(hostname, "session", e)
        return None

    # Persist session to database
    blob = pickle.dumps(sess)
    token = base64.b64encode(blob).decode("utf-8")
    shared_state.values["database"]("sessions").update_store(hostname, token)

    clear_hostname_issue(hostname)
    return sess


def retrieve_and_validate_session(shared_state):
    """
    Retrieve session from database or create a new one.

    Args:
        shared_state: Shared state object

    Returns:
        requests.Session or None
    """
    if not is_site_usable(shared_state, hostname):
        return None

    db = shared_state.values["database"]("sessions")
    token = db.retrieve(hostname)
    if not token:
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
    """
    Invalidate the current session.

    Args:
        shared_state: Shared state object
    """
    db = shared_state.values["database"]("sessions")
    db.delete(hostname)
    debug(translate("Session marked as invalid!"))


def _persist_session_to_db(shared_state, sess):
    """
    Serialize & store the given requests.Session into the database under `hostname`.

    Args:
        shared_state: Shared state object
        sess: requests.Session to persist
    """
    blob = pickle.dumps(sess)
    token = base64.b64encode(blob).decode("utf-8")
    shared_state.values["database"]("sessions").update_store(hostname, token)


def fetch_via_requests_session(
    shared_state,
    method: str,
    target_url: str,
    post_data: dict = None,
    get_params: dict = None,
    timeout: int | None = None,
):
    """
    Execute request using the session.

    Args:
        shared_state: Shared state object
        method: "GET" or "POST"
        target_url: URL to fetch
        post_data: POST data (for POST requests)
        get_params: URL parameters (for GET requests)
        timeout: Request timeout in seconds

    Returns:
        Response object
    """
    if timeout is None:
        timeout = SESSION_REQUEST_TIMEOUT_SECONDS

    sess = retrieve_and_validate_session(shared_state)
    if not sess:
        raise SkippedSiteError(
            f"Site '{hostname}' not usable (login skipped or no credentials)"
        )

    # Execute request
    if method.upper() == "GET":
        r = sess.get(target_url, params=get_params, timeout=timeout)
    else:  # POST
        r = sess.post(target_url, data=post_data, timeout=timeout)

    r.raise_for_status()

    # Re-persist cookies, since the site might have modified them during the request
    _persist_session_to_db(shared_state, sess)

    return r
