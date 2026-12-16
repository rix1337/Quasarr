# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""The sites page: built-in templates first, the site wizard for the rest.

Users paste the hostnames they know. Quasarr checks each one against the
built-in templates, adds the matches, and points only the leftovers to the
wizard. Passwords never reach the page; site text is shown as text only.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime
from urllib.parse import quote

import requests
from bottle import abort, redirect, request, response

from quasarr.constants import (
    FEED_REQUEST_TIMEOUT_SECONDS,
    SEARCH_CAT_BOOKS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_CAT_SHOWS_ANIME,
    SEARCH_CAT_SHOWS_DOCUMENTARY,
    SEARCH_CAT_XXX,
)
from quasarr.providers import web_server
from quasarr.providers.auth import require_api_key
from quasarr.providers.hostname_issues import (
    clear_hostname_issue,
    get_all_hostname_issues,
    is_unresolved_name,
    refresh_configured_hostnames,
)
from quasarr.providers.html_images import LANGUAGE_FLAG_EMOJI
from quasarr.providers.shared_state import extract_valid_hostname
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.sites import render_site_page, render_sites

# hostnames checked at once; each check loads up to a few pages of that site
MAX_HOSTNAMES = 40
# lines that name their site need no network check, so a list may hold many
MAX_NAMED_HOSTNAMES = 300
_CHECK_WORKERS = 6
_KV_LINE = re.compile(r"^\s*([A-Za-z]{2})\s*[=:]\s*(\S+)\s*$")
_KV_EMPTY = re.compile(r"^\s*([A-Za-z]{2})\s*[=:]\s*$")
_KV_SKIP = re.compile(r"^\s*(?:[#;]|\[[^\]]*\]\s*$)")
CATEGORY_LABELS = (
    (SEARCH_CAT_MOVIES, "Movies"),
    (SEARCH_CAT_SHOWS, "TV"),
    (SEARCH_CAT_SHOWS_ANIME, "Anime"),
    (SEARCH_CAT_SHOWS_DOCUMENTARY, "Docs"),
    (SEARCH_CAT_MUSIC, "Music"),
    (SEARCH_CAT_BOOKS, "Books"),
    (SEARCH_CAT_XXX, "Adult"),
)
_LANGUAGES = {"de": "German", "en": "English", "fr": "French"}


def _clean_hostname(raw):
    value = str(raw or "").strip().lower()
    value = re.sub(r"^[a-z]+://", "", value)
    value = re.split(r"[/?#\s]", value, maxsplit=1)[0]
    return value.removeprefix("www.").strip(".")


def _login_section(key):
    return "JUNKIES" if key in ("dj", "sj") else key.upper()


def _describe(source):
    """What a site offers and needs, for the page's chips."""
    categories = set(source.supported_categories)
    return {
        "lang": source.language,
        "language": _LANGUAGES.get(source.language, source.language),
        "flag": LANGUAGE_FLAG_EMOJI.get(source.language, ""),
        "kinds": [label for cat, label in CATEGORY_LABELS if cat in categories],
        "needs_login": bool(source.requires_login),
        "needs_account": bool(source.requires_account),
        "invite_only": bool(source.invite_only),
        "needs_flaresolverr": bool(source.requires_flaresolverr),
    }


def _status(key, issues, missing):
    """Traffic light and a sentence for one configured site."""
    if missing:
        return "warn", "Setup required"
    issue = issues.get(key)
    if issue:
        operation = issue.get("operation") or "use"
        return (
            "error",
            f"Last {operation} failed: {issue.get('error', 'unknown error')}",
        )
    return "ok", "Working"


def _failure(key, issues, state):
    """Structured last failure for the page to translate; empty when healthy."""
    issue = issues.get(key) if state == "error" else None
    if not issue:
        return {"operation": "", "error": ""}
    return {
        "operation": issue.get("operation") or "use",
        "error": str(issue.get("error") or "unknown error"),
    }


def site_issue_count(sites):
    """Count each site once, excluding deliberately disabled sites."""
    return sum(bool(site["missing"]) or site["state"] == "error" for site in sites)


def sites_overview(shared_state, onboarding=False, include_days=False):
    """Configured sites (built-in and custom) and the built-in catalog.

    Onboarding collects service settings in the following steps. Report the
    requirements there too, without linking to runtime-only settings. The
    statistics history behind the daily lights is read only on request.
    """
    from quasarr.search.sources.helpers import (
        get_radarr_required_hostnames,
        get_sonarr_required_hostnames,
    )
    from quasarr.search.sources.templates import get_templates, is_modified
    from quasarr.storage.custom_sources import load_definitions
    from quasarr.storage.setup.arr import missing_arr_client_requirement
    from quasarr.storage.setup.radarr import is_radarr_configured
    from quasarr.storage.setup.sonarr import is_sonarr_configured

    hostnames = Config("Hostnames")
    skip_login = DataBase("skip_login")
    issues = get_all_hostname_issues()
    radarr_required = set(get_radarr_required_hostnames())
    sonarr_required = set(get_sonarr_required_hostnames())
    radarr_ok = is_radarr_configured(shared_state)
    sonarr_ok = is_sonarr_configured(shared_state)
    flaresolverr_ready = _flaresolverr_ready(shared_state)

    def requirements(key, about):
        missing = []
        if about.get("needs_flaresolverr") and not flaresolverr_ready:
            missing.append("FlareSolverr")
        client = missing_arr_client_requirement(
            key, radarr_required, sonarr_required, radarr_ok, sonarr_ok
        )
        if client:
            missing.append(client)
        return missing

    def depends_on(key, about):
        """The services the site works through, whether or not they are set up."""
        needed = ["FlareSolverr"] if about.get("needs_flaresolverr") else []
        in_radarr, in_sonarr = key in radarr_required, key in sonarr_required
        if in_radarr and in_sonarr:
            needed.append("Radarr or Sonarr")
        elif in_radarr:
            needed.append("Radarr")
        elif in_sonarr:
            needed.append("Sonarr")
        return needed

    history = _history(shared_state) if include_days else None
    sites = []
    catalog = []
    for key, source in sorted(get_templates().items()):
        hostname = str(hostnames.get(key) or "").strip()
        about = _describe(source)
        catalog.append({"key": key.upper(), "added": bool(hostname), **about})
        if not hostname:
            continue
        login_user = ""
        missing = requirements(key, about)
        if source.requires_login:
            credentials = Config(_login_section(key))
            login_user = str(credentials.get("user") or "")
            if (
                skip_login.retrieve(key)
                or not login_user
                or not credentials.get("password")
            ):
                missing.append("Login")
        state, text = _status(key, issues, missing)
        sites.append(
            {
                "kind": "builtin",
                "key": key.upper(),
                "name": key.upper(),
                "hostname": hostname,
                "state": state,
                "status": text,
                **_failure(key, issues, state),
                "missing": missing,
                "requires": depends_on(key, about),
                "login_user": login_user,
                "modified": is_modified(key),
                "days": _days_for(history, key, silent=bool(missing)),
                **about,
            }
        )

    from quasarr.search.sources.helpers.custom_source import CustomSource

    for key, definition in sorted(load_definitions().items()):
        try:
            about = _describe(CustomSource(definition))
        except Exception:
            about = {"language": "", "flag": "", "kinds": []}
        if definition.get("enabled") is False:
            missing = []
            state, text = "warn", "Switched off"
        else:
            missing = requirements(key, about)
            state, text = _status(key, issues, missing)
        sites.append(
            {
                "kind": "custom",
                "enabled": definition.get("enabled") is not False,
                "missing": missing,
                "requires": (
                    depends_on(key, about)
                    if definition.get("enabled") is not False
                    else []
                ),
                "key": key.upper(),
                "name": str(definition.get("name") or key.upper()),
                "hostname": str(definition.get("hostname") or ""),
                "days": _days_for(
                    history,
                    key,
                    silent=bool(missing) or definition.get("enabled") is False,
                ),
                "state": state,
                "status": text,
                **_failure(key, issues, state),
                **about,
            }
        )
    return {"sites": sites, "catalog": catalog}


def _flaresolverr_ready(shared_state):
    try:
        from quasarr.providers.utils import is_flaresolverr_available

        return is_flaresolverr_available(shared_state)
    except Exception:
        return False


# apply_sites records the configured sites once, not once per address
_recording_paused = ContextVar("sites_recording_paused", default=False)


def _record_sites():
    if not _recording_paused.get():
        refresh_configured_hostnames()


def parse_hostname_list(text):
    """Hostnames from pasted text: one per line or separated by spaces/commas.

    Community lists write ``xx = hostname``; such a line names its site.
    Named lines need no network check, so only unnamed ones are capped tightly.
    """
    return _read_hostname_list(text)[0]


def _read_hostname_list(text):
    """The entries and the ones left out (repeated or over the cap), in order."""
    entries = []
    dropped = []
    seen = set()
    named = unnamed = 0
    for line in str(text or "").splitlines():
        # comments and section headers of a config-style list are no addresses
        if _KV_SKIP.match(line):
            continue
        empty = _KV_EMPTY.match(line)
        if empty:
            # a key with nothing after it is one invalid line, not junk tokens
            entries.append({"hostname": "", "key": empty.group(1).lower()})
            continue
        match = _KV_LINE.match(line)
        if match:
            parts = [(match.group(1).lower(), match.group(2))]
        else:
            parts = [(None, part) for part in re.split(r"[\s,;]+", line) if part]
        for key, raw in parts:
            hostname = _clean_hostname(raw)
            if not hostname:
                continue
            if hostname in seen:
                dropped.append({"hostname": hostname, "key": key, "reason": "twice"})
                continue
            if key and named < MAX_NAMED_HOSTNAMES:
                named += 1
            elif not key and unnamed < MAX_HOSTNAMES:
                unnamed += 1
            else:
                dropped.append(
                    {
                        "hostname": hostname,
                        "key": key,
                        "reason": "limit",
                        "max": MAX_NAMED_HOSTNAMES if key else MAX_HOSTNAMES,
                    }
                )
                continue
            seen.add(hostname)
            entries.append({"hostname": hostname, "key": key})
    return entries, dropped


def _site_using(hostname):
    """Key and display name of the site already set to this hostname, if any."""
    from quasarr.search.sources.templates import get_templates
    from quasarr.storage.custom_sources import load_definitions

    configured = Config("Hostnames")
    for key in get_templates():
        if str(configured.get(key) or "").lower().removeprefix("www.") == hostname:
            return key.upper(), key.upper()
    for definition in load_definitions().values():
        if definition.get("hostname") == hostname:
            key = str(definition.get("key") or "").upper()
            return key, str(definition.get("name") or key)
    return None


def plan_import(text):
    """What importing pasted lines would change, without any network call.

    Lines that name their site are resolved here; unnamed ones are marked
    ``check`` for the caller to identify one by one.
    """
    from quasarr.search.sources.templates import get_templates

    templates = get_templates()
    configured = Config("Hostnames")
    lines = []
    planned = set()
    entries, dropped = _read_hostname_list(text)
    for entry in entries:
        hostname, named = entry["hostname"], entry["key"]
        line = {
            "hostname": hostname,
            "key": named.upper() if named else None,
            "kind": "check",
            "previous": "",
            "error": "",
            "error_args": {},
        }
        lines.append(line)
        if not hostname:
            line.update(
                kind="invalid",
                error="No address after {key} =",
                error_args={"key": named.upper()},
            )
            continue
        if named and named in planned:
            line.update(kind="invalid", error="Listed twice")
            continue
        holder = _site_using(hostname)
        if holder:
            line.update(kind="unchanged", key=holder[0])
        elif named:
            if named not in templates:
                line.update(
                    kind="invalid",
                    error="{key} is not a known site",
                    error_args={"key": named.upper()},
                )
                continue
            checked = extract_valid_hostname(hostname, named)
            domain = checked.get("domain")
            if not domain:
                line.update(
                    kind="invalid",
                    error=checked.get("error") or "Not a valid address",
                    error_args=checked.get("error_args") or {},
                )
                continue
            current = str(configured.get(named) or "").strip().lower()
            line["hostname"] = domain
            if current.removeprefix("www.") == domain.lower():
                line["kind"] = "unchanged"
            elif current:
                line.update(kind="moved", previous=current)
            else:
                line["kind"] = "new"
            planned.add(named)
    # nothing is dropped silently: what was left out is listed with its reason
    for entry in dropped:
        line = {
            "hostname": entry["hostname"],
            "key": entry["key"].upper() if entry["key"] else None,
            "kind": "invalid",
            "previous": "",
            "error": "Listed twice",
            "error_args": {},
        }
        if entry["reason"] == "limit":
            line.update(
                error="Over the limit of {max} lines", error_args={"max": entry["max"]}
            )
        lines.append(line)
    return lines


def apply_sites(entries):
    """Set or clear several built-in addresses; reports what each one was before.

    A key listed twice reports its first previous address, so undoing the
    applied entries in reverse order always ends at the original.
    """
    from quasarr.search.sources.templates import get_templates

    templates = get_templates()
    applied, failed = [], []
    originals = {}
    paused = _recording_paused.set(True)
    try:
        _apply_entries(entries, templates, originals, applied, failed)
    finally:
        _recording_paused.reset(paused)
    if applied:
        refresh_configured_hostnames()
    return applied, failed


def _apply_entries(entries, templates, originals, applied, failed):
    for entry in entries:
        if not isinstance(entry, dict):
            failed.append({"key": "", "hostname": "", "error": "Invalid entry"})
            continue
        key = str(entry.get("key") or "").lower()
        hostname = str(entry.get("hostname") or "").strip()
        if key not in templates:
            failed.append(
                {
                    "key": key.upper(),
                    "hostname": hostname,
                    "error": "Unknown built-in site",
                }
            )
            continue
        current = str(Config("Hostnames").get(key) or "")
        previous = originals.setdefault(key, current)
        if previous and entry.get("restore") is not True:
            _restorable[key] = previous
        if hostname and entry.get("restore") is True:
            error = _restore_builtin_address(key, hostname)
        elif hostname:
            error = add_builtin_site(key, hostname)
        else:
            error = _clear_builtin_address(key)
        if error:
            failed.append(
                {"key": key.upper(), "hostname": hostname, **error_payload(error)}
            )
        else:
            applied.append(
                {"key": key.upper(), "hostname": hostname, "previous": previous}
            )


def _restore_builtin_address(key, hostname):
    """Put a previous address back exactly as it was, when it still fits the key.

    Only the value a removal or an apply just replaced is taken as it is; any other address
    goes through the normal check and normalising.
    """
    if _restorable.get(key) != hostname or not extract_valid_hostname(
        _clean_hostname(hostname), key
    ).get("domain"):
        return add_builtin_site(key, hostname)
    _restorable.pop(key, None)
    # the recorded problem stays: a removal keeps it, so the undo returns the exact state
    Config("Hostnames").save(key, hostname)
    _record_sites()
    return None


def check_hostname(shared_state, hostname, named_key=None, fetch=None):
    """What Quasarr can do with one hostname, without saving anything."""
    from quasarr.search.sources.helpers.custom_source import (
        DefinitionError,
        fetch_markup,
        normalize_hostname,
    )
    from quasarr.search.sources.helpers.custom_suggest import detect_templates
    from quasarr.search.sources.templates import get_templates

    result = {"hostname": hostname, "verified": [], "possible": [], "added_as": None}
    try:
        hostname = normalize_hostname(hostname)
    except DefinitionError as e:
        reason = str(e).split(": ", 1)[-1]
        result["blocked"] = reason[:1].upper() + reason[1:]
        return result
    except ValueError:
        # a pasted junk line the URL parser refuses, such as an unclosed bracket
        result["blocked"] = "Not a valid address"
        return result
    result["hostname"] = hostname

    templates = get_templates()
    holder = _site_using(hostname)
    if holder:
        result["added_as"] = holder[1]
        return result

    if named_key:
        if named_key in templates and extract_valid_hostname(hostname, named_key).get(
            "domain"
        ):
            result["named"] = named_key.upper()
        else:
            result["named_error"] = "{key} does not fit this hostname"
            result["named_error_args"] = {"key": named_key.upper()}

    fits = [
        key for key in templates if extract_valid_hostname(hostname, key).get("domain")
    ]
    url = f"https://{hostname}/"
    page = (fetch or fetch_markup)(
        shared_state, url, FEED_REQUEST_TIMEOUT_SECONDS, False
    )
    if page.error:
        result["unreachable"], result["unreachable_args"] = _short_error(page)
    verified = {
        match["key"].lower(): match["rows"]
        for match in detect_templates(
            shared_state, page.markup or "", url, hostname, fetch=fetch
        )
    }
    for key in sorted(verified, key=verified.get, reverse=True):
        result["verified"].append(_candidate(templates[key], key, verified[key]))
    for key in fits:
        if key not in verified:
            result["possible"].append(_candidate(templates[key], key, None))
    return result


def _short_error(page):
    """A fetch error as a catalog key and its values, in words a user can act on."""
    if page.status:
        return "it answered with HTTP {status}", {"status": page.status}
    if isinstance(page.cause, requests.Timeout):
        return "it did not answer in time", {}
    if isinstance(page.cause, requests.exceptions.SSLError):
        return "its certificate failed the check", {}
    if isinstance(page.cause, requests.ConnectionError) and is_unresolved_name(
        page.cause
    ):
        return "the name does not resolve", {}
    return "the connection failed", {}


def _candidate(source, key, rows):
    return {"key": key.upper(), "rows": rows, **_describe(source)}


def check_hostnames(shared_state, text):
    entries = parse_hostname_list(text)[:MAX_HOSTNAMES]
    if not entries:
        return []
    with ThreadPoolExecutor(max_workers=min(_CHECK_WORKERS, len(entries))) as pool:
        return list(
            pool.map(
                lambda entry: check_hostname(
                    shared_state, entry["hostname"], entry["key"]
                ),
                entries,
            )
        )


class AddressError(str):
    """An error the page translates: the text is a catalog key, ``values`` fill it."""

    def __new__(cls, text, values=None):
        error = super().__new__(cls, text)
        error.values = dict(values or {})
        return error


def error_payload(error):
    """The error fields a JSON answer carries for one error."""
    return {"error": str(error), "error_args": getattr(error, "values", {})}


def add_builtin_site(key, hostname):
    """Point a built-in template at a hostname; returns an error or None."""
    from quasarr.search.sources.templates import get_templates

    key = str(key or "").lower()
    if key not in get_templates():
        return AddressError("Unknown built-in site")
    checked = extract_valid_hostname(_clean_hostname(hostname), key)
    if not checked.get("domain"):
        if checked.get("error"):
            return AddressError(checked["error"], checked.get("error_args"))
        return AddressError(
            checked.get("message", "Invalid hostname").removeprefix("Error: ")
        )
    Config("Hostnames").save(key, checked["domain"])
    clear_hostname_issue(key)
    _record_sites()
    return None


# What a removal or an apply replaced, per key: Undo may put back exactly that and nothing else.
_restorable = {}


def _clear_builtin_address(key, keep_issue=False):
    Config("Hostnames").save(key, "")
    if not keep_issue:
        clear_hostname_issue(key)
    _record_sites()


def remove_site(key):
    """Clear a built-in address or delete a custom site; resetting a changed
    built-in template is the separate DELETE .../template."""
    from quasarr.search.sources.templates import get_templates
    from quasarr.storage.custom_sources import delete_definition

    key = str(key or "").lower()
    if key in get_templates():
        previous = str(Config("Hostnames").get(key) or "")
        if previous:
            _restorable[key] = previous
        _clear_builtin_address(key, keep_issue=True)
        return True
    deleted = delete_definition(key)
    if deleted:
        refresh_configured_hostnames()
    return deleted


def verify_site(shared_state, key):
    """Run one site's own feed on its saved address; saves nothing."""
    from quasarr.search.sources.helpers import custom_suggest
    from quasarr.search.sources.templates import get_templates
    from quasarr.storage.custom_sources import load_definitions

    key = str(key or "").lower()
    custom = load_definitions().get(key)
    if key not in get_templates() and custom is None:
        return None
    if custom is not None:
        if custom.get("enabled") is False:
            return {"success": True, "ok": False, "error": "It is switched off"}
        run = (custom_suggest.trial_custom_rows, shared_state, custom)
    else:
        hostname = str(Config("Hostnames").get(key) or "").strip()
        if not hostname:
            return {"success": True, "ok": False, "error": "It has no address yet"}
        from quasarr.search.sources.templates import build_template
        from quasarr.storage.template_overrides import load_overrides

        changes = load_overrides().get(key)
        if changes:
            try:
                build_template(key, changes)
            except Exception:
                # changes that no longer build are skipped, as get_templates does
                changes = None
        run = (custom_suggest.trial_feed_rows, shared_state, key, hostname, changes)
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(*run)
    try:
        rows = future.result(timeout=custom_suggest.TRIAL_SECONDS)
    except TimeoutError:
        return {"success": True, "ok": False, "error": "did not answer in time"}
    except Exception:
        return {"success": True, "ok": False, "error": "the check failed"}
    finally:
        # a slow site keeps running on its own; the answer does not wait for it
        pool.shutdown(wait=False, cancel_futures=True)
    if not rows:
        return {"success": True, "ok": False, "rows": 0, "error": "found no releases"}
    # a reader that reads releases settles an old recorded failure
    clear_hostname_issue(key)
    return {"success": True, "ok": True, "rows": rows}


def _history(shared_state):
    """Statistics history, read once per overview; None when unavailable."""
    from quasarr.providers.statistics import StatsHelper

    try:
        return StatsHelper(shared_state).get_history(record=False)
    except Exception:
        return None


def _days_for(history, key, silent=False, count=7):
    """Result of the last days for one site: error, timeout, ok or None.

    A site that cannot search (setup missing or switched off) has no ``ok``
    days: nothing proves it worked, so they read as no data. Neither has a day
    the site was not set up yet, or one whose sites were never recorded.
    """
    if not history:
        return []
    try:
        name = key.upper()
        configured = history.get("configured")
        result = []
        for index in range(len(history["days"]))[-count:]:
            if name in history["issue_hosts"][index]:
                state = "error"
            elif name in history["timeout_hosts"][index]:
                state = "timeout"
            elif history["hosts"][index] is None:
                state = None
            else:
                known = configured[index] if configured else None
                state = None if silent or known is None or name not in known else "ok"
            result.append({"day": history["days"][index], "state": state})
        return result
    except Exception:
        return []


def site_detail(shared_state, key, onboarding=False):
    """Everything the site page shows; None for a site Quasarr does not know."""
    key = str(key or "").lower()
    overview = sites_overview(shared_state, onboarding, include_days=True)
    site = next((s for s in overview["sites"] if s["key"].lower() == key), None)
    if site is None:
        entry = next((c for c in overview["catalog"] if c["key"].lower() == key), None)
        if not entry:
            return None
        return {"configured": False, **entry, "edit_url": f"/sites/edit/{key}"}
    builtin = site["kind"] == "builtin"
    issue = get_all_hostname_issues().get(key)
    if issue and issue.get("timestamp"):
        # stored without an offset; the browser needs one to say "5 minutes ago"
        try:
            issue = {
                **issue,
                "timestamp": datetime.fromisoformat(issue["timestamp"])
                .astimezone()
                .isoformat(),
            }
        except (TypeError, ValueError):
            pass
    return {
        "configured": True,
        **site,
        "issue": issue,
        "edit_url": ("/sites/edit/" if builtin else "/sources/custom/") + key,
    }


def set_site_enabled(key, enabled):
    """Switch a custom site off or on. Returns an error message or None."""
    from quasarr.search.sources.templates import get_templates
    from quasarr.storage.custom_sources import load_definitions, save_definition

    key = str(key or "").lower()
    definition = load_definitions().get(key)
    if definition is None:
        if key in get_templates():
            return "Built-in sites are switched off by removing their address"
        return None
    try:
        save_definition({**definition, "enabled": bool(enabled)})
    except ValueError as e:
        return str(e)
    refresh_configured_hostnames()
    return ""


def _edit_url(key):
    """Where a known site is edited; None for an unknown key, without any overview."""
    from quasarr.search.sources.templates import get_template_keys
    from quasarr.storage.custom_sources import load_definitions

    key = str(key or "").lower()
    if key in get_template_keys():
        return f"/sites/edit/{key}"
    if key in load_definitions():
        return f"/sources/custom/{key}"
    return None


def setup_site_routes(app, shared_state, onboarding=False):
    from quasarr.storage.setup.site_editor import setup_site_editor_routes

    setup_site_editor_routes(app, shared_state, onboarding)

    @app.get("/sites/new/reader")
    def new_site_reader():
        """Teach Quasarr a new site; registered before the key route below."""
        address = (request.query.get("address") or "").strip()
        redirect(
            "/sources/custom?hostname=" + quote(address, safe="")
            if address
            else "/sources/custom"
        )

    @app.get("/sites/<key>")
    def site_page(key):
        key = key.lower()
        if _edit_url(key) is None:
            abort(404, "Unknown site")
        return render_site_page({"onboarding": onboarding, "key": key.upper()})

    @app.get("/sites/<key>/reader")
    def site_reader(key):
        url = _edit_url(key)
        if not url:
            abort(404, "Unknown site")
        redirect(url)

    @app.get("/api/sites/<key>/detail")
    @require_api_key
    def get_site_detail(key):
        response.content_type = "application/json"
        response.set_header("Cache-Control", "no-store")
        detail = site_detail(shared_state, key, onboarding)
        if detail is None:
            response.status = 404
            return {"success": False, "error": "Unknown site"}
        return {"success": True, **detail}

    @app.post("/api/sites/plan")
    @require_api_key
    def plan_sites():
        """What a pasted list would change; saves nothing and fetches nothing."""
        response.content_type = "application/json"
        lines = plan_import((request.json or {}).get("text", ""))
        if not lines:
            response.status = 400
            return {"success": False, "error": "Enter at least one hostname."}
        return {"success": True, "lines": lines}

    @app.post("/api/sites/apply")
    @require_api_key
    def apply_site_changes():
        response.content_type = "application/json"
        entries = (request.json or {}).get("sites") or []
        if not isinstance(entries, list):
            response.status = 400
            return {"success": False, "error": "sites must be a list"}
        applied, failed = apply_sites(entries)
        return {"success": not failed, "applied": applied, "failed": failed}

    @app.post("/api/sites/<key>/enabled")
    @require_api_key
    def set_enabled_api(key):
        response.content_type = "application/json"
        enabled = (request.json or {}).get("enabled")
        if not isinstance(enabled, bool):
            response.status = 400
            return {"success": False, "error": "enabled must be true or false"}
        error = set_site_enabled(key, enabled)
        if error is None:
            response.status = 404
            return {"success": False, "error": "Unknown site"}
        if error:
            response.status = 400
            return {"success": False, "error": error}
        return {"success": True, "enabled": enabled}

    @app.post("/api/sites/<key>/verify")
    @require_api_key
    def verify_site_api(key):
        response.content_type = "application/json"
        result = verify_site(shared_state, key)
        if result is None:
            response.status = 404
            return {"success": False, "error": "Unknown built-in site"}
        return result

    @app.get("/api/sites")
    @require_api_key
    def list_sites():
        response.content_type = "application/json"
        response.set_header("Cache-Control", "no-store")
        view = request.query.get("view")
        # only the full view shows the daily lights, so only it reads the history
        overview = sites_overview(shared_state, onboarding, include_days=not view)
        result = {"success": True, "issue_count": site_issue_count(overview["sites"])}
        if view == "list":
            result["sites"] = overview["sites"]
        elif not view:
            result.update(overview)
        return result

    @app.post("/api/sites/check")
    @require_api_key
    def check_sites():
        """Check pasted hostnames against the built-in sites; saves nothing."""
        response.content_type = "application/json"
        data = request.json or {}
        results = check_hostnames(shared_state, data.get("hostnames", ""))
        if not results:
            response.status = 400
            return {"success": False, "error": "Enter at least one hostname."}
        return {"success": True, "results": results}

    @app.put("/api/sites/<key>")
    @require_api_key
    def put_site(key):
        response.content_type = "application/json"
        error = add_builtin_site(key, (request.json or {}).get("hostname"))
        if error:
            response.status = 400
            return {"success": False, **error_payload(error)}
        return {"success": True}

    @app.delete("/api/sites/<key>")
    @require_api_key
    def delete_site(key):
        response.content_type = "application/json"
        if not remove_site(key):
            response.status = 404
            return {"success": False, "error": "Unknown site"}
        return {"success": True}

    if onboarding:

        @app.post("/api/sites/finish-setup")
        @require_api_key
        def finish_setup():
            response.content_type = "application/json"
            from quasarr.storage.config import get_clean_hostnames
            from quasarr.storage.custom_sources import get_custom_sources

            if not get_clean_hostnames(shared_state) and not get_custom_sources():
                response.status = 400
                return {"success": False, "error": "Add a site first."}
            web_server.finish_setup_step()
            return {"success": True}


def sites_page(shared_state, onboarding=False):
    config = {
        "onboarding": onboarding,
        "import_url": Config("Settings").get("hostnames_url") or "",
        "max": MAX_HOSTNAMES,
    }
    return render_sites(config)
