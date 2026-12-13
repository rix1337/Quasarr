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

import requests
from bottle import request, response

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
    record_configured_hostnames,
)
from quasarr.providers.html_images import FLAG_SVGS, LANGUAGE_FLAG_EMOJI
from quasarr.providers.html_templates import json_for_script, render_form
from quasarr.providers.shared_state import extract_valid_hostname
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

# hostnames checked at once; each check loads up to a few pages of that site
MAX_HOSTNAMES = 40
_CHECK_WORKERS = 6
_KV_LINE = re.compile(r"^\s*([A-Za-z]{2})\s*[=:]\s*(\S+)\s*$")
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


def _status(key, issues, problem=None):
    """Traffic light and a sentence for one configured site."""
    if problem:
        return "warn", problem
    issue = issues.get(key)
    if issue:
        operation = issue.get("operation") or "use"
        return (
            "error",
            f"Last {operation} failed: {issue.get('error', 'unknown error')}",
        )
    return "ok", "Working"


def sites_overview(shared_state, onboarding=False):
    """Configured sites (built-in and custom) and the built-in catalog.

    Onboarding asks for FlareSolverr and the *arr apps after this page, so
    their absence is no problem yet.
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

    sites = []
    catalog = []
    for key, source in sorted(get_templates().items()):
        hostname = str(hostnames.get(key) or "").strip()
        about = _describe(source)
        catalog.append({"key": key.upper(), "added": bool(hostname), **about})
        if not hostname:
            continue
        login_user = ""
        if source.requires_login:
            login_user = str(Config(_login_section(key)).get("user") or "")
        problem = None
        if source.requires_login and skip_login.retrieve(key):
            problem = "Login skipped: Quasarr cannot search this site without it."
        elif source.requires_login and not login_user:
            problem = "Needs your login for this site."
        elif onboarding:
            pass
        elif source.requires_flaresolverr and not flaresolverr_ready:
            problem = "Needs FlareSolverr, which is not set up."
        else:
            missing = missing_arr_client_requirement(
                key, radarr_required, sonarr_required, radarr_ok, sonarr_ok
            )
            if missing:
                problem = f"Needs {missing} for titles. Set it up on the home page."
        state, text = _status(key, issues, problem)
        sites.append(
            {
                "kind": "builtin",
                "key": key.upper(),
                "name": key.upper(),
                "hostname": hostname,
                "state": state,
                "status": text,
                "login_user": login_user,
                "modified": is_modified(key),
                **about,
            }
        )

    from quasarr.search.sources.helpers.custom_source import CustomSource

    for key, definition in sorted(load_definitions().items()):
        try:
            about = _describe(CustomSource(definition))
        except Exception:
            about = {"language": "", "flag": "", "kinds": []}
        state, text = _status(key, issues)
        if definition.get("enabled") is False:
            state, text = "warn", "Switched off"
        sites.append(
            {
                "kind": "custom",
                "key": key.upper(),
                "name": str(definition.get("name") or key.upper()),
                "hostname": str(definition.get("hostname") or ""),
                "state": state,
                "status": text,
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


def parse_hostname_list(text):
    """Hostnames from pasted text: one per line or separated by spaces/commas.

    Community lists write ``xx = hostname``; such a line names its site.
    """
    entries = []
    seen = set()
    for line in str(text or "").splitlines():
        match = _KV_LINE.match(line)
        if match:
            parts = [(match.group(1).lower(), match.group(2))]
        else:
            parts = [(None, part) for part in re.split(r"[\s,;]+", line) if part]
        for key, raw in parts:
            hostname = _clean_hostname(raw)
            if hostname and hostname not in seen:
                seen.add(hostname)
                entries.append({"hostname": hostname, "key": key})
    return entries[:MAX_HOSTNAMES]


def check_hostname(shared_state, hostname, named_key=None, fetch=None):
    """What Quasarr can do with one hostname, without saving anything."""
    from quasarr.search.sources.helpers.custom_source import (
        DefinitionError,
        fetch_markup,
        normalize_hostname,
    )
    from quasarr.search.sources.helpers.custom_suggest import detect_templates
    from quasarr.search.sources.templates import get_templates
    from quasarr.storage.custom_sources import load_definitions

    result = {"hostname": hostname, "verified": [], "possible": [], "added_as": None}
    try:
        hostname = normalize_hostname(hostname)
    except DefinitionError as e:
        result["blocked"] = str(e).split(": ", 1)[-1]
        return result
    result["hostname"] = hostname

    configured = Config("Hostnames")
    templates = get_templates()
    for key in templates:
        if str(configured.get(key) or "").lower().removeprefix("www.") == hostname:
            result["added_as"] = key.upper()
            return result
    for definition in load_definitions().values():
        if definition.get("hostname") == hostname:
            result["added_as"] = str(
                definition.get("name") or definition["key"].upper()
            )
            return result

    if named_key:
        if named_key in templates and extract_valid_hostname(hostname, named_key).get(
            "domain"
        ):
            result["named"] = named_key.upper()
        else:
            result["named_error"] = f"{named_key.upper()} does not fit this hostname"

    fits = [
        key for key in templates if extract_valid_hostname(hostname, key).get("domain")
    ]
    url = f"https://{hostname}/"
    page = (fetch or fetch_markup)(
        shared_state, url, FEED_REQUEST_TIMEOUT_SECONDS, False
    )
    if page.error:
        result["unreachable"] = _short_error(page)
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
    """A fetch error in words a user can act on."""
    if page.status:
        return f"it answered with HTTP {page.status}"
    if isinstance(page.cause, requests.Timeout):
        return "it did not answer in time"
    if isinstance(page.cause, requests.exceptions.SSLError):
        return "its certificate failed the check"
    if isinstance(page.cause, requests.ConnectionError) and is_unresolved_name(
        page.cause
    ):
        return "the name does not resolve"
    return "the connection failed"


def _candidate(source, key, rows):
    return {"key": key.upper(), "rows": rows, **_describe(source)}


def check_hostnames(shared_state, text):
    entries = parse_hostname_list(text)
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


def add_builtin_site(key, hostname):
    """Point a built-in template at a hostname; returns an error or None."""
    from quasarr.search.sources.templates import get_templates

    key = str(key or "").lower()
    if key not in get_templates():
        return "Unknown built-in site"
    checked = extract_valid_hostname(_clean_hostname(hostname), key)
    if not checked.get("domain"):
        return checked.get("message", "Invalid hostname").removeprefix("Error: ")
    Config("Hostnames").save(key, checked["domain"])
    clear_hostname_issue(key)
    try:
        record_configured_hostnames()
    except Exception:
        pass
    return None


def remove_site(key):
    from quasarr.search.sources.templates import get_templates
    from quasarr.storage.custom_sources import delete_definition

    key = str(key or "").lower()
    if key in get_templates():
        from quasarr.search.sources.templates import is_modified
        from quasarr.storage.template_overrides import delete_override

        # removing a changed built-in site restores its shipped template
        if is_modified(key):
            delete_override(key)
            return True
        Config("Hostnames").save(key, "")
        clear_hostname_issue(key)
        try:
            record_configured_hostnames()
        except Exception:
            pass
        return True
    return delete_definition(key)


def setup_site_routes(app, shared_state, onboarding=False):
    from quasarr.storage.setup.site_editor import setup_site_editor_routes

    setup_site_editor_routes(app, shared_state, onboarding)

    @app.get("/api/sites")
    @require_api_key
    def list_sites():
        response.content_type = "application/json"
        return {"success": True, **sites_overview(shared_state, onboarding)}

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
            return {"success": False, "error": error}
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
        "flags": FLAG_SVGS,
        "import_url": Config("Settings").get("hostnames_url") or "",
        "max": MAX_HOSTNAMES,
    }
    title = "Add your sites" if onboarding else "Sites"
    body = (
        '<script type="application/json" id="sites-config">'
        + json_for_script(config)
        + "</script>"
        + _PAGE_HTML.replace("{{BACK}}", "" if onboarding else _BACK_BUTTON)
    )
    return render_form(
        title,
        body,
        '<link rel="stylesheet" href="/static/sites.css"><script src="/static/sites.js"></script>',
    )


_BACK_BUTTON = '<button type="button" class="btn-secondary" onclick="location.href=\'/\'">Back</button>'

_PAGE_HTML = """
<div class="sites" id="sites">
  <section class="sites-card" aria-labelledby="add-title">
    <div class="section-tools"><h3 id="add-title">Add sites</h3>
      <a href="/sources/custom">Create or import a template</a>
    </div>
    <p class="sites-lead">Paste the addresses of the sites you use, one per line. Quasarr checks which of them it
      already knows. Lines such as <code>xy = example.org</code> from community lists work too.</p>
    <label for="add-input" class="visually-hidden">Hostnames</label>
    <textarea id="add-input" rows="3" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off"
      placeholder="example.org"></textarea>
    <div class="sites-row">
      <button type="button" class="btn-primary" id="add-check">Check</button>
      <button type="button" class="link-button" id="import-toggle" aria-expanded="false">or load a list from a URL</button>
    </div>
    <div id="import-box" hidden>
      <label for="import-url">Address of a hostname list</label>
      <div class="sites-row">
        <input id="import-url" type="url" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://…">
        <button type="button" class="btn-secondary" id="import-load">Load</button>
      </div>
    </div>
    <div id="check-results" aria-live="polite"></div>
  </section>

  <section class="sites-card" aria-labelledby="mine-title">
    <div class="section-tools"><h3 id="mine-title">Your sites</h3>
      <input type="search" id="site-filter" aria-label="Filter sites" placeholder="Filter sites" hidden>
    </div>
    <p id="no-sites-found" hidden>No matching sites</p>
    <div id="attention" aria-live="polite"></div>
    <ul class="site-list" id="site-list"></ul>
    <p class="sites-empty" id="sites-empty" hidden>No sites yet. Add one above.</p>
  </section>

  <details class="sites-card" id="catalog-box">
    <summary>All built-in sites</summary>
    <p class="hint">Quasarr ships support for these sites. Each needs its address, which Quasarr does not provide.</p>
    <div class="catalog" id="catalog"></div>
  </details>



  <div class="sites-footer">
    {{BACK}}
    <button type="button" class="btn-primary" id="finish" hidden disabled>Continue</button>
  </div>
</div>
"""
