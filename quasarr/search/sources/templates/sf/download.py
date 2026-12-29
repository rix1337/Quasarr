# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
import time
from datetime import datetime

import requests
from bs4 import BeautifulSoup

from quasarr.constants import DOWNLOAD_REQUEST_TIMEOUT_SECONDS
from quasarr.downloads.mirror_filters import link_priority_rank, mirror_allowed
from quasarr.downloads.sources.helpers.abstract_source import AbstractDownloadSource
from quasarr.downloads.sources.helpers.redirect import resolve_crypter_redirect
from quasarr.i18n import LogMessage, translate
from quasarr.providers.cloudflare import LazyBrowserSolverSession
from quasarr.providers.hostname_issues import (
    SiteRateLimitedError,
    is_rate_limited,
    mark_hostname_issue,
)
from quasarr.providers.log import debug, info, warn
from quasarr.search.sources.templates import site_url

# SF lifts its request limit after roughly ten seconds. One grab waits at most
# this often in total, so Sonarr still gets its answer in time.
RATE_LIMIT_WAIT_SECONDS = 5
RATE_LIMIT_MAX_WAITS = 5


class _RateLimitedSession:
    """Waits out SF's request limit, which covers pages, API and redirects alike."""

    def __init__(self, session):
        self.session = session
        self.waits_left = RATE_LIMIT_MAX_WAITS

    def get(self, *args, **kwargs):
        while is_rate_limited(response := self.session.get(*args, **kwargs)):
            if not self.waits_left:
                error = SiteRateLimitedError(Source.initials)
                mark_hostname_issue(Source.initials, "download", error)
                raise error
            self.waits_left -= 1
            time.sleep(RATE_LIMIT_WAIT_SECONDS)
        return response


class Source(AbstractDownloadSource):
    initials = "sf"

    def get_download_links(self, shared_state, url, mirrors, title, password):
        cf_session = LazyBrowserSolverSession(shared_state)
        try:
            return self._get_download_links(
                shared_state, url, mirrors, title, password, cf_session
            )
        finally:
            cf_session.close()

    def _get_download_links(
        self, shared_state, url, mirrors, title, password, cf_session
    ):
        """
        SF source handler - resolves redirects and returns filecrypt links.
        """
        cf_session = _RateLimitedSession(cf_session)
        sf = shared_state.values["config"]("Hostnames").get(Source.initials)
        user_agent = shared_state.values["user_agent"]

        # Handle external redirect URLs
        if url.startswith(f"https://{sf}/external"):
            resolved_url = _resolve_sf_redirect(url, user_agent, cf_session)
            if not resolved_url:
                return {"links": [], "imdb_id": None}
            return {"links": [[resolved_url, "filecrypt"]], "imdb_id": None}

        # Handle series page URLs - need to find the right release
        season = _is_last_section_integer(url)
        requested = _parse_release(title, season) or _parse_release(title)
        if not requested:
            return {"links": [], "imdb_id": None}

        try:
            if not season:
                season = "ALL"

            headers = {"User-Agent": user_agent}
            r = cf_session.get(
                url,
                headers,
                DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                request_get=requests.get,
            )
            r.raise_for_status()
            series_page = r.text
            soup = BeautifulSoup(series_page, "html.parser")

            # Extract IMDb id if present
            imdb_id = None
            a_imdb = soup.find("a", href=re.compile(r"imdb\.com/title/tt\d+"))
            if a_imdb:
                m = re.search(r"(tt\d+)", a_imdb["href"])
                if m:
                    imdb_id = m.group(1)
                    debug(translate("Found IMDb id: {imdb_id}", imdb_id=imdb_id))

            season_id = re.findall(r"initSeason\('(.+?)\',", series_page)[0]
            epoch = str(datetime.now().timestamp()).replace(".", "")[:-3]
            api_url = site_url(
                shared_state,
                Source.initials,
                "api_season",
                season_id=season_id,
                season=season,
                epoch=epoch,
            )

            r = cf_session.get(
                api_url,
                headers,
                DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                request_get=requests.get,
            )
            r.raise_for_status()
            try:
                data = r.json()["html"]
            except ValueError:
                epoch = str(datetime.now().timestamp()).replace(".", "")[:-3]
                api_url = site_url(
                    shared_state,
                    Source.initials,
                    "api_season",
                    season_id=season_id,
                    season="ALL",
                    epoch=epoch,
                )
                r = cf_session.get(
                    api_url,
                    headers,
                    DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                    request_get=requests.get,
                )
                r.raise_for_status()
                data = r.json()["html"]

            content = BeautifulSoup(data, "html.parser")
            candidates = []
            for item in content.find_all("h3"):
                try:
                    details = item.parent.parent.parent
                    name = details.find("small").text.strip()
                    entry = _parse_release(name, int(requested["season"]))
                    rank = _entry_rank(entry, requested)
                    if rank is not None:
                        candidates.append((rank, entry, name, details))
                except Exception:
                    continue

            if not candidates:
                return {"links": [], "imdb_id": None}

            # Another variant must not stand in for a release that is listed itself.
            candidates = [c for c in candidates if not c[0][0]] or candidates

            selected = []
            offline_count = 0
            for _, entry, name, details in sorted(candidates, key=lambda c: c[0]):
                info(translate('Release "{name}" found at: {url}', name=name, url=url))
                mirrors_dict = _parse_mirrors(f"https://{sf}", details)
                links = mirrors_dict.get("season", {})
                if requested["episodes"] and not entry["episodes"]:
                    # Never widen an episode request to the whole season pack.
                    links = next(
                        (
                            e["links"]
                            for e in mirrors_dict.get("episodes", [])
                            if [e["number"]] == requested["episodes"]
                        ),
                        {},
                    )
                allowed = _select_mirrors(links, mirrors)
                offline = mirrors_dict.get("offline", ())
                selected = [link for link in allowed if link[0] not in offline]
                offline_count += len(allowed) - len(selected)
                if selected:
                    break

            if offline_count:
                info(
                    translate(
                        "Filtered out {count} offline link(s)", count=offline_count
                    )
                )
                if not selected:
                    return {
                        "links": [],
                        "imdb_id": imdb_id,
                        "error": LogMessage(
                            'All verifiable links are offline for "{title}" on {label} - "{source_url}"',
                            title=title,
                            label=Source.initials.upper(),
                            source_url=url,
                        ),
                        "terminal": True,
                    }

            if not selected:
                info(
                    translate(
                        "Could not find any of mirrors '{mirrors}' for '{title}'",
                        mirrors=mirrors,
                        title=title,
                    )
                )
                return {"links": [], "imdb_id": imdb_id}

            resolved = []
            for release_url, mirror_name in selected:
                real_url = _resolve_sf_redirect(release_url, user_agent, cf_session)
                if real_url:
                    resolved.append([real_url, mirror_name])
            return {"links": resolved, "imdb_id": imdb_id}
        except SiteRateLimitedError:
            raise
        except Exception as e:
            mark_hostname_issue(Source.initials, "download", e)

        return {"links": [], "imdb_id": None}


def _parse_release(title, season=None):
    # The page's season and the greedy name keep markers in the show name or tags out.
    number = r"\d+" if season is None else rf"0*{season}"
    match = re.match(
        rf"^(?P<name>.+)\.S(?P<season>{number})(?P<episodes>(?:-?E\d+)*)\."
        r"(?P<tags>.+?)(?:-(?P<group>[\w/-]+))?$",
        title,
        re.IGNORECASE,
    )
    if not match:
        return None
    resolution = re.search(r"\d+[pi]\b", match["tags"], re.IGNORECASE)
    return {
        "title": title.lower(),
        "name": match["name"].lower(),
        "season": match["season"],
        "episodes": [int(n) for n in re.findall(r"\d+", match["episodes"])],
        "tags": match["tags"].lower(),
        "resolution": resolution.group().lower() if resolution else None,
        # Without a group only the same tags match; no group name contains a dot.
        "groups": (
            set(match["group"].lower().split("/"))
            if match["group"]
            else {f".{match['tags'].lower()}"}
        ),
        "season_title": (
            title[: match.start("episodes")] + title[match.end("episodes") :]
        ).lower(),
    }


def _entry_rank(entry, requested):
    """(is another variant, order); lower is better, None if the entry does not fit."""
    if (
        not entry
        or any(entry[k] != requested[k] for k in ("name", "season", "resolution"))
        or entry["groups"].isdisjoint(requested["groups"])
        or (entry["episodes"] and entry["episodes"] != requested["episodes"])
    ):
        return None
    if entry["title"] == requested["title"]:
        return False, 0
    if entry["title"] == requested["season_title"]:
        return False, 1
    return entry["tags"] != requested["tags"], 2 if entry["episodes"] else 3


def _select_mirrors(links, mirrors):
    """Every allowed mirror's link, whitelisted ones first in category priority order."""
    ranked = sorted(
        (
            (link_priority_rank([link, name], mirrors), link, name.lower())
            for name, link in links.items()
        ),
        key=lambda item: item[0],
    )
    return [(link, name) for _, link, name in ranked if mirror_allowed(name, mirrors)]


def _parse_mirrors(base_url, entry):
    """
    Parse season and episode mirror links from an SF release entry.

    "offline" holds the links SF marks as offline ("off") or incomplete ("mix").
    """
    mirrors = {}
    try:
        host_map = {
            "1F": "1fichier",
            "DD": "ddownload",
            "KA": "katfile",
            "RG": "rapidgator",
            "TB": "turbobit",
        }

        h3 = entry.select_one("h3")
        name = h3.get_text(separator=" ", strip=True) if h3 else ""

        season = {}
        for anchor in entry.select("a.dlb.row"):
            if anchor.find_parent("div.list.simple"):
                continue
            host = anchor.get_text(strip=True)
            if len(host) > 2:
                season[host] = f"{base_url}{anchor['href']}"

        if not season:
            fallback = next(
                (
                    anchor
                    for anchor in entry.select("a.dlb.row")
                    if not anchor.find_parent("div.list.simple")
                ),
                None,
            )
            if fallback:
                season["filecrypt"] = f"{base_url}{fallback['href']}"

        episodes = []
        for episode_row in entry.select("div.list.simple > div.row"):
            if "head" in episode_row.get("class", []):
                continue

            columns = episode_row.find_all("div", recursive=False)
            number = int(columns[0].get_text(strip=True).rstrip("."))
            title = columns[1].get_text(strip=True)

            episode_links = {}
            for anchor in episode_row.select("div.row > a.dlb.row"):
                host = anchor.get_text(strip=True)
                full_host = host_map.get(host, host)
                episode_links[full_host] = f"{base_url}{anchor['href']}"

            episodes.append({"number": number, "title": title, "links": episode_links})

        offline = {
            f"{base_url}{anchor['href']}"
            for anchor in entry.select("a.dlb.row")
            if anchor.select_one("i.st.off, i.st.mix")
        }

        mirrors = {
            "name": name,
            "season": season,
            "episodes": episodes,
            "offline": offline,
        }
    except Exception as e:
        warn(translate("Error parsing mirrors: {e}", e=e))
        mark_hostname_issue(Source.initials, "download", e)

    return mirrors


def _is_last_section_integer(url):
    last_section = url.rstrip("/").split("/")[-1]
    if last_section.isdigit() and len(last_section) <= 3:
        return int(last_section)
    return None


def _resolve_sf_redirect(url, user_agent, cf_session):
    """Resolve manually until blocked, then let the shared browser session follow.

    SF only publishes crypter containers, so off-site final URLs are not accepted.
    """
    return resolve_crypter_redirect(
        url, user_agent, cf_session, Source.initials, accept_offsite=False
    )
