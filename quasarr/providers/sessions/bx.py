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


hostname = "bx"


def _clean_host(raw):
    val = str(raw or "").strip().lower()
    for prefix in ("https://", "http://"):
        if val.startswith(prefix):
            val = val[len(prefix) :]
    if val.startswith("www."):
        val = val[4:]
    return val.split("/", 1)[0].strip()


def create_and_persist_session(shared_state):
    """Create and persist a logged-in XenForo session using user and password."""
    cfg = shared_state.values["config"]("Hostnames")
    host = _clean_host(cfg.get(hostname))
    if not host:
        debug(translate("hostname not configured"))
        return None

    credentials_cfg = shared_state.values["config"](hostname.upper())
    user = credentials_cfg.get("user")
    password = credentials_cfg.get("password")

    if not user or not password:
        info(translate("Missing credentials - user and password are required"))
        mark_hostname_issue(hostname, "session", LogMessage("Missing credentials"))
        return None

    sess = requests.Session()
    ua = shared_state.values["user_agent"]
    sess.headers.update({"User-Agent": ua})

    try:
        login_page_url = f"https://{host}/login/"
        login_r = sess.get(login_page_url, timeout=SESSION_REQUEST_TIMEOUT_SECONDS)
        login_r.raise_for_status()

        soup = BeautifulSoup(login_r.text, "html.parser")
        csrf_input = soup.find("input", {"name": "_xfToken"})

        if not csrf_input or not csrf_input.get("value"):
            if 'data-logged-in="true"' not in login_r.text:
                info(translate("Could not find CSRF token on login page"))
                mark_hostname_issue(
                    hostname, "session", LogMessage("Could not find CSRF token")
                )
                return None
        else:
            login_data = {
                "login": user,
                "password": password,
                "_xfToken": csrf_input["value"],
                "remember": "1",
                "_xfRedirect": f"https://{host}/",
            }
            submit_r = sess.post(
                f"https://{host}/login/login",
                data=login_data,
                timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
            )
            submit_r.raise_for_status()

        verify_r = sess.get(f"https://{host}/", timeout=SESSION_REQUEST_TIMEOUT_SECONDS)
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

    _persist_session_to_db(shared_state, sess)
    clear_hostname_issue(hostname)
    return sess


def retrieve_and_validate_session(shared_state):
    """Retrieve session from database or create a new one."""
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
    """Invalidate the current persisted session."""
    db = shared_state.values["database"]("sessions")
    db.delete(hostname)
    debug(translate("Session marked as invalid!"))


def _persist_session_to_db(shared_state, sess):
    blob = pickle.dumps(sess)
    token = base64.b64encode(blob).decode("utf-8")
    shared_state.values["database"]("sessions").update_store(hostname, token)


def _execute_request(sess, method, target_url, post_data, get_params, timeout):
    if method.upper() == "GET":
        return sess.get(target_url, params=get_params, timeout=timeout)
    return sess.post(target_url, data=post_data, timeout=timeout)


def fetch_via_requests_session(
    shared_state,
    method: str,
    target_url: str,
    post_data: dict = None,
    get_params=None,
    timeout: int | None = None,
):
    """Execute a session-authenticated request, refreshing once if logged out."""
    if timeout is None:
        timeout = SESSION_REQUEST_TIMEOUT_SECONDS

    sess = retrieve_and_validate_session(shared_state)
    if not sess:
        raise SkippedSiteError(
            f"Site '{hostname}' not usable (login skipped or no credentials)"
        )

    r = _execute_request(sess, method, target_url, post_data, get_params, timeout)
    content_type = r.headers.get("Content-Type", "")
    if r.status_code == 403 or (
        "text/html" in content_type and 'data-logged-in="false"' in r.text[:4000]
    ):
        invalidate_session(shared_state)
        sess = create_and_persist_session(shared_state)
        if not sess:
            r.raise_for_status()
        r = _execute_request(sess, method, target_url, post_data, get_params, timeout)

    r.raise_for_status()
    _persist_session_to_db(shared_state, sess)
    return r
