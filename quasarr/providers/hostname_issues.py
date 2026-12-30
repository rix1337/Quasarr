# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""
Hostname Issues Tracker - Uses lazy imports to avoid circular dependency
"""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime

import requests
from urllib3.exceptions import NameResolutionError

from quasarr.i18n import LogMessage, translate
from quasarr.providers.log import debug, log_source_issue

# Overloaded or rate-limiting sites, including Cloudflare's origin errors (52x).
# 401 and 403 are not here: a rejected login or blocked request is a broken integration.
UNREACHABLE_HTTP_STATUSES = frozenset({429, 502, 503, 504, 520, 521, 522, 523, 524})


class SiteUnreachableError(Exception):
    """The site could not be reached or served: an IP ban, a rate limit, or
    the browser not solving in time. Not something Quasarr can fix."""


class BrowserBusyError(SiteUnreachableError, requests.RequestException, RuntimeError):
    """The browser had no room for a request, which says nothing about the site.

    A SiteUnreachableError, RequestException and RuntimeError because callers
    already handle those as "not available right now".
    """

    def __init__(self):
        self.reason = LogMessage(
            "The browser is busy with other requests. Try again in a moment."
        )
        super().__init__(self.reason)


class SiteRateLimitedError(SiteUnreachableError):
    """The site refused a request for now; the release itself did not fail."""

    def __init__(self, shorthand):
        self.reason = LogMessage(
            "{source} is limiting requests. Try again in a moment.",
            source=shorthand.upper(),
        )
        super().__init__("Request limit reached")


def is_rate_limited(response):
    if response.status_code == 429:
        return True
    # The rate-limit JSON can arrive with HTTP 200, including via the browser.
    if '"limit reached"' not in response.text:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("error") == "limit reached"


# a trial run of a site's code (checking a pasted hostname) records no issues
_quiet = ContextVar("quiet_hostname_issues", default=False)


@contextmanager
def quiet_hostname_issues():
    token = _quiet.set(True)
    try:
        yield
    finally:
        _quiet.reset(token)


def _get_db(table_name):
    """Lazy import to avoid circular dependency."""
    from quasarr.storage.sqlite_database import DataBase

    return DataBase(table_name)


def is_site_unreachable(error):
    """Whether a failure is the web's, not a broken integration or a bug.

    Classifies by type, never by message text. A plain string describes an
    issue Quasarr detected itself, which is always an error.
    """
    if isinstance(error, (SiteUnreachableError, requests.Timeout)):
        return True
    if isinstance(error, requests.HTTPError):
        response = error.response
        return (
            response is not None and response.status_code in UNREACHABLE_HTTP_STATUSES
        )
    # includes names that no longer resolve: a dead domain is the user's setting
    return isinstance(error, requests.ConnectionError)


def is_unresolved_name(error):
    """Whether a connection failed because the hostname does not resolve."""
    reason = error.args[0] if error.args else None
    return isinstance(getattr(reason, "reason", reason), NameResolutionError)


def mark_hostname_issue(shorthand, operation, error):
    """Record a source failure; ``error`` is the exception or a description."""
    if _quiet.get() or isinstance(error, BrowserBusyError):
        return
    shorthand = shorthand.lower()
    message = str(error) or type(error).__name__
    unreachable = is_site_unreachable(error)
    if not unreachable:
        # These lines prefill issue reports. Keep their wording stable across locales.
        log_source_issue(shorthand, operation, message)

    db = _get_db("hostname_issues")

    issue_data = {
        "operation": operation,
        "error": message[:500],
        "timestamp": datetime.now().isoformat(),
    }

    db.update_store(shorthand, json.dumps(issue_data))

    # marks the day as affected for the statistics chart; must never break callers
    try:
        from quasarr.providers.statistics import prune_daily

        stats_db = _get_db("statistics")
        prune_daily(stats_db)
        # "timeout" rows predate the wider meaning; the key stays for stored history
        kind = "timeout" if unreachable else "issue"
        stats_db.update_store(f"{kind}:{date.today().isoformat()}:{shorthand}", "1")
        record_configured_hostnames(refresh=False)
    except Exception:
        pass


def record_configured_hostnames(refresh=True):
    """Snapshot today's configured hostname count for the statistics chart.

    refresh=False keeps an existing snapshot so frequent issue marks stay cheap.
    """
    from quasarr.search.sources.helpers import get_hostnames
    from quasarr.storage.config import Config

    stats_db = _get_db("statistics")
    today = date.today().isoformat()
    day_key = f"hosts:{today}:n"
    if not refresh and stats_db.retrieve(day_key) is not None:
        return

    hostnames = Config("Hostnames").get_many(get_hostnames())
    configured = [name for name, hostname in hostnames.items() if hostname]
    # stored before the custom sources load: an unreadable one marks an issue,
    # which calls back here and must find today's count
    stats_db.update_many({day_key: str(len(configured))})

    # which sites were set up today: a site has no good days before it was added.
    # The "_" row marks a day whose sites are known; older days only have the count.
    try:
        from quasarr.storage.custom_sources import load_definitions

        configured += list(load_definitions())
    except Exception:
        pass
    stats_db.update_many(
        {f"hostkeys:{today}:{name.lower()}": "1" for name in [*configured, "_"]}
    )


def refresh_configured_hostnames():
    """Record today's configured sites after the set changed; never raises."""
    try:
        record_configured_hostnames()
    except Exception as e:
        debug(translate("Could not record the configured sites: {e}", e=e))


def clear_hostname_issue(shorthand):
    if _quiet.get():
        return
    shorthand = shorthand.lower()
    db = _get_db("hostname_issues")
    db.delete(shorthand)


def get_hostname_issue(shorthand):
    shorthand = shorthand.lower()
    db = _get_db("hostname_issues")
    data = db.retrieve(shorthand)

    if data:
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            return None
    return None


def get_all_hostname_issues():
    db = _get_db("hostname_issues")
    all_data = db.retrieve_all_titles()

    issues = {}
    if all_data:
        for shorthand, data in all_data:
            try:
                issues[shorthand] = json.loads(data)
            except json.JSONDecodeError:
                continue

    return issues


def clear_all_hostname_issues():
    db = _get_db("hostname_issues")
    all_data = db.retrieve_all_titles() or []
    for shorthand, _data in all_data:
        db.delete(shorthand)
    return len(all_data)
