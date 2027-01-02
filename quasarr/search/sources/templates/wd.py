# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
import uuid
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from quasarr.constants import DOWNLOAD_REQUEST_TIMEOUT_SECONDS
from quasarr.i18n import LogMessage, translate
from quasarr.providers.cloudflare import (
    browser_solver_create_session,
    browser_solver_destroy_session,
    browser_solver_get,
    is_cloudflare_challenge,
)
from quasarr.providers.hostname_issues import mark_hostname_issue
from quasarr.providers.log import debug, info
from quasarr.providers.utils import (
    NAVIGATION_CHAIN_READ_JS,
    detect_crypter_type,
    first_crypter_in_chain,
    is_browser_solver_available,
    navigation_chain_recorder_js,
)

SECTIONS = {7000: "Ebooks", 2000: "Movies", 5000: "Serien", 3000: "Music/Audio"}


def _rows():
    return {
        "item": "table.table tbody tr.lh-sm",
        # the link also holds the upload date, which is not part of the name
        "title": {"selector": "a.upload-link", "without": "div.preview-text"},
        "link": {"selector": "a.upload-link", "attr": "href", "quote": True},
        "size": {"selector": "span.element-size", "required": True},
        "date": {"selector": "a.upload-link div.preview-text", "zone": "de"},
        "title_cleanup": "none",
        "date_fallback": "hour_ago",
        "find_imdb": False,
        "dedupe": False,
    }


TEMPLATE = {
    "name": "WD",
    "language": "de",
    "capabilities": {
        "requires_browser_solver": True,
        "supports_date_numbering": True,
        "supports_phrase": True,
    },
    # magazine names are rewritten for search results only
    "magazine_titles": "search",
    "feeds": [
        {"category": category, "url": f"https://{{host}}/{section}"}
        for category, section in SECTIONS.items()
    ],
    "list": _rows(),
    "search": {
        "mode": "title",
        "phrase": True,
        "url": "https://{host}/search?q={q}",
        "categories": list(SECTIONS),
        "match": "query",
        "imdb_identity": "fill",
        "append_year": True,
        "filters": ["skip_xxx", "require_quality", "no_spaces"],
        "filters_except": [7000],
    },
    "search_list": _rows(),
    "download": {"password": "hostname"},
    # download links redirect through the solver session that loaded the page
    "hooks": {"download": "download"},
}


def download(site, shared_state, url, mirrors, title, password):
    """
    WD source handler - resolves redirects and returns protected download links.
    """
    wd = site.hostname

    # Try normal request first
    text = None
    status_code = None
    session_id = None

    try:
        headers = {"User-Agent": shared_state.values["user_agent"]}
        r = requests.get(
            url,
            headers=headers,
            timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
        )
        # Don't raise for status yet, check for 403/challenge
        if r.status_code == 403 or is_cloudflare_challenge(r.text):
            raise requests.RequestException("Cloudflare protection detected")
        r.raise_for_status()
        text = r.text
        status_code = r.status_code
    except Exception as e:
        # If blocked or failed, try the browser
        if is_browser_solver_available(shared_state):
            debug(
                translate("Encountered Cloudflare on download. Trying the browser...")
            )
            # Create a temporary browser session for this download attempt
            session_id = str(uuid.uuid4())
            created_session = browser_solver_create_session(shared_state, session_id)
            if not created_session:
                info(
                    translate(
                        "Could not create a browser session. Proceeding without session..."
                    )
                )
                session_id = None
            else:
                debug(
                    translate(
                        "Created browser session: {session_id}",
                        session_id=session_id,
                    )
                )

            try:
                r = browser_solver_get(
                    shared_state,
                    url,
                    timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                    session_id=session_id,
                )
                if r.status_code == 403 or is_cloudflare_challenge(r.text):
                    info(
                        translate(
                            "Could not bypass Cloudflare protection with the browser!"
                        )
                    )
                    mark_hostname_issue(
                        site.initials,
                        "download",
                        LogMessage("Cloudflare challenge failed"),
                    )
                    if session_id:
                        browser_solver_destroy_session(shared_state, session_id)
                    return {"links": [], "imdb_id": None}
                text = r.text
                status_code = r.status_code
            except Exception as fs_err:
                info(
                    translate("Access failed via the browser: {fs_err}", fs_err=fs_err)
                )
                if session_id:
                    browser_solver_destroy_session(shared_state, session_id)
                return {"links": [], "imdb_id": None}
        else:
            info(
                translate(
                    "Site has been updated or is protected. Grabbing download links for {title} not possible! ({e})",
                    title=title,
                    e=e,
                )
            )
            mark_hostname_issue(site.initials, "download", e)
            return {"links": [], "imdb_id": None}

    try:
        if status_code and status_code >= 400:
            mark_hostname_issue(
                site.initials,
                "download",
                requests.HTTPError(f"Download error: {status_code}", response=r),
            )

        soup = BeautifulSoup(text, "html.parser")

        # extract IMDb id if present
        imdb_id = None
        a_imdb = soup.find("a", href=re.compile(r"imdb\.com/title/tt\d+"))
        if a_imdb:
            m = re.search(r"(tt\d+)", a_imdb["href"])
            if m:
                imdb_id = m.group(1)
                debug(translate("Found IMDb id: {imdb_id}", imdb_id=imdb_id))

        # find Downloads card
        header = soup.find(
            "div",
            class_="card-header",
            string=re.compile(r"^\s*Downloads\s*$", re.IGNORECASE),
        )
        if not header:
            info(
                translate(
                    "Downloads section not found. Grabbing download links for {title} not possible!",
                    title=title,
                )
            )
            return {"links": [], "imdb_id": None}

        card = header.find_parent("div", class_="card")
        body = card.find("div", class_="card-body")
        link_tags = body.find_all(
            "a", href=True, class_=lambda c: c and "background-" in c
        )

        results = []
        try:
            for a in link_tags:
                # determine hoster
                hoster = a.get_text(strip=True) or None
                if not hoster:
                    for cls in a.get("class", []):
                        if cls.startswith("background-"):
                            hoster = cls.split("-", 1)[1]
                            break

                # skip unwanted mirrors before spending a browser request on them
                if mirrors and not any(
                    m.lower() in (hoster or "").lower() for m in mirrors
                ):
                    debug(
                        translate(
                            'Skipping link from "{hoster}" (not in desired mirrors "{mirrors}")!',
                            hoster=hoster,
                            mirrors=mirrors,
                        )
                    )
                    continue

                full_link = urljoin(f"https://{wd}", a["href"])

                # resolve any redirects using the same session (or requests if no session)
                resolved = _resolve_wd_redirect(
                    shared_state, full_link, session_id=session_id
                )

                if resolved:
                    if resolved.endswith("/404.html"):
                        info(translate("Link {resolved} is dead!", resolved=resolved))
                        continue

                    results.append([resolved, hoster])
        except Exception as e:
            info(
                translate(
                    "Site has been updated. Parsing download links for {title} not possible! Error: {e}",
                    title=title,
                    e=e,
                )
            )

        return {
            "links": results,
            "imdb_id": imdb_id,
        }

    except Exception as e:
        info(
            translate(
                "Site has been updated. Grabbing download links for {title} not possible! Error: {e}",
                title=title,
                e=e,
            )
        )
        return {"links": [], "imdb_id": None}
    finally:
        # Always destroy the session if we created one
        if session_id:
            debug(
                translate(
                    "Destroying browser session: {session_id}",
                    session_id=session_id,
                )
            )
            browser_solver_destroy_session(shared_state, session_id)


def _resolve_wd_redirect(shared_state, url, session_id=None):
    """
    Follow redirects for a WD mirror URL and return the final destination.
    """
    # Try the browser first if available and session_id is provided
    if session_id and is_browser_solver_available(shared_state):
        chain_token, chain_recorder_js = navigation_chain_recorder_js()
        try:
            r = browser_solver_get(
                shared_state,
                url,
                timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                session_id=session_id,
                document_start_js=chain_recorder_js,
                execute_js=NAVIGATION_CHAIN_READ_JS,
            )
            # The solver browser may have followed the chain past the real crypter
            # into a hostile ad; take the first crypter it walked and ignore the rest.
            crypter_url = first_crypter_in_chain(
                getattr(r, "execute_js_result", None), chain_token
            )
            if crypter_url is not None:
                return crypter_url
            if r.url.endswith("/404.html"):
                return None
            if detect_crypter_type(r.url) == "filecrypt":
                return r.url
            if r.status_code == 200 and r.url != url:
                return r.url
            info(
                translate(
                    "Blocked attempt to resolve {url}. Status: {status_code}",
                    url=url,
                    status_code=r.status_code,
                )
            )
        except Exception as e:
            info(
                translate(
                    "Browser error fetching redirected URL for {url}: {e}",
                    url=url,
                    e=e,
                )
            )
            # Fallback to requests if the browser fails?
            # For now, let's assume if FS is configured we should rely on it or fail.
            # But the user asked to reconsider "without cloudflare".

    # Fallback to regular requests if the browser was not used or failed
    try:
        user_agent = shared_state.values["user_agent"]
        current_url = url
        visited = set()
        session = requests.Session()

        for _hop in range(8):
            if current_url in visited:
                debug(
                    translate(
                        "WD redirect loop detected for {current_url}",
                        current_url=current_url,
                    )
                )
                return None
            visited.add(current_url)

            if detect_crypter_type(current_url) is not None:
                return current_url

            r = session.get(
                current_url,
                allow_redirects=False,
                timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                headers={"User-Agent": user_agent},
            )

            location = (r.headers.get("Location") or "").strip()
            if location:
                next_url = urljoin(current_url, location)
                debug(
                    translate(
                        "Redirected from {current_url} to {next_url}",
                        current_url=current_url,
                        next_url=next_url,
                    )
                )
                if next_url.endswith("/404.html"):
                    return None
                current_url = next_url
                continue

            final_url = (r.url or current_url).strip()
            if final_url.endswith("/404.html"):
                return None
            if detect_crypter_type(final_url) == "filecrypt":
                return final_url
            if r.status_code >= 400:
                info(
                    translate(
                        "Blocked attempt to resolve {url}. Status: {status_code}",
                        url=url,
                        status_code=r.status_code,
                    )
                )
                return None
            info(
                translate(
                    "Blocked attempt to resolve {url}. Your IP may be banned. Try again later.",
                    url=url,
                )
            )
            return None
    except Exception as e:
        info(translate("Error fetching redirected URL for {url}: {e}", url=url, e=e))
        mark_hostname_issue("wd", "download", e)
    return None
