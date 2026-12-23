# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import html
import re
import time
import traceback
import warnings
from datetime import datetime
from urllib.parse import urlencode, urlsplit

import requests
from bs4 import XMLParsedAsHTMLWarning

from quasarr.constants import (
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_SHOWS,
    SEARCH_CAT_SHOWS_ANIME,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.hostname_issues import clear_hostname_issue, mark_hostname_issue
from quasarr.providers.imdb_metadata import get_localized_title, get_year
from quasarr.providers.log import debug, info, trace, warn
from quasarr.providers.utils import (
    generate_download_link,
    get_base_search_category_id,
    is_imdb_id,
    is_valid_release,
)
from quasarr.search.sources.helpers.search_release import SearchRelease
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.search.sources.templates import site_url
from quasarr.search.sources.templates.wx.download import HIDE_CX_MIRROR_USER_IDS
from quasarr.storage.publish_dates import fallback_date

warnings.filterwarnings(
    "ignore", category=XMLParsedAsHTMLWarning
)  # we dont want to use lxml


class Source(AbstractSearchSource):
    initials = "wx"
    language = "de"
    supports_imdb = True
    supports_phrase = False
    supports_date_numbering = False
    supported_categories = [SEARCH_CAT_MOVIES, SEARCH_CAT_SHOWS, SEARCH_CAT_SHOWS_ANIME]

    def feed(self, shared_state, start_time, search_category):
        """The template reads WX's feed; this module only searches."""
        return []

    def search(
        self,
        shared_state: shared_state,
        start_time: float,
        search_category: str,
        search_string: str = "",
        season: int = None,
        episode: int = None,
    ) -> list[SearchRelease]:
        """
        Search using internal API.
        Deduplicates results by fulltitle - each unique release appears only once.
        """
        releases = []
        host = shared_state.values["config"]("Hostnames").get(self.initials)

        base_search_category = get_base_search_category_id(search_category)

        imdb_id = is_imdb_id(search_string)
        if imdb_id:
            debug(translate("Received IMDb ID: <y>{imdb_id}</y>", imdb_id=imdb_id))
            title = get_localized_title(shared_state, imdb_id, "de", search_category)
            if not title:
                info(translate("No title found for IMDb '{imdb_id}'", imdb_id=imdb_id))
                return releases
            trace(
                translate(
                    "Resolved IMDb '{imdb_id}' to: '{title}'",
                    imdb_id=imdb_id,
                    title=title,
                )
            )
            search_string = html.unescape(title)
        else:
            debug(
                translate(
                    "Using search string directly: '{search_string}'",
                    search_string=search_string,
                )
            )

        api_url = site_url(shared_state, self.initials, "api_search")

        headers = {
            "User-Agent": shared_state.values["user_agent"],
            "Accept": "application/json, text/plain, */*",
            "Referer": site_url(shared_state, self.initials, "search_page"),
        }

        params = {
            "__LOAD_P": "",
            "per_page": 50,
            "q": search_string,
            "selectedTypes": "",
            "selectedGenres": "",
            "types": "movie,series,anime",
            "genres": "",
            "years": year if (year := get_year(imdb_id)) else "",
            "ratings": "",
            "page": 1,
            "sortBy": "latest",
            "sortOrder": "desc",
        }

        if base_search_category == SEARCH_CAT_SHOWS:
            params["types"] = "series,anime"
            if search_category == SEARCH_CAT_SHOWS_ANIME:
                params["types"] = "anime"
        elif base_search_category == SEARCH_CAT_MOVIES:
            params["types"] = "movie"
        else:
            warn(
                translate(
                    "Unknown search category: {search_category}",
                    search_category=search_category,
                )
            )
            return releases

        trace(translate("Searching: '{search_string}'", search_string=search_string))

        try:
            r = requests.get(
                api_url,
                headers=headers,
                params=params,
                timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
            )
            r.raise_for_status()

            data = r.json()

            if "items" in data and "data" in data["items"]:
                items = data["items"]["data"]
            elif "data" in data:
                items = data["data"]
            elif "results" in data:
                items = data["results"]
            else:
                items = data if isinstance(data, list) else []

            trace(translate("Found {count} items in search results", count=len(items)))

            # Track seen titles to deduplicate (mirrors have same fulltitle)
            seen_titles = set()
            seen_synthesized = set()

            for item in items:
                try:
                    uid = item.get("uid")
                    if not uid:
                        debug(translate("Item has no UID, skipping"))
                        continue

                    trace(translate("Fetching details for UID: {uid}", uid=uid))

                    detail_url = site_url(
                        shared_state, self.initials, "api_detail", uid=uid
                    )
                    detail_r = requests.get(
                        detail_url,
                        headers=headers,
                        timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                    )
                    detail_r.raise_for_status()

                    detail_data = detail_r.json()

                    if "item" in detail_data:
                        detail_item = detail_data["item"]
                    else:
                        detail_item = detail_data

                    item_imdb_id = detail_item.get("imdb_id") or detail_item.get(
                        "imdbid"
                    )
                    if not item_imdb_id and "options" in detail_item:
                        item_imdb_id = detail_item["options"].get("imdb_id")

                    if item_imdb_id and imdb_id and item_imdb_id != imdb_id:
                        debug(
                            translate(
                                "IMDb-ID mismatch ({imdb_id} != {item_imdb_id}), skipping item",
                                imdb_id=imdb_id,
                                item_imdb_id=item_imdb_id,
                            )
                        )
                        continue

                    # The entry proves its own identity; prefer it over the
                    # title, which may be a localized form the releases lack.
                    identity_confirmed = bool(imdb_id and item_imdb_id == imdb_id)

                    if item_imdb_id is None:
                        item_imdb_id = imdb_id

                    match_string = imdb_id if identity_confirmed else search_string

                    source = site_url(shared_state, self.initials, "detail", uid=uid)

                    main_title = (
                        detail_item.get("fulltitle")
                        or detail_item.get("title")
                        or detail_item.get("name")
                    )
                    if main_title:
                        title = html.unescape(main_title)
                        title = title.replace(" ", ".")

                        if is_valid_release(
                            title, search_category, match_string, season, episode
                        ):
                            # Skip if we've already seen this exact title
                            if title in seen_titles:
                                debug(
                                    translate(
                                        "Skipping duplicate main title: {title}",
                                        title=title,
                                    )
                                )
                            else:
                                seen_titles.add(title)
                                published = detail_item.get(
                                    "updated_at"
                                ) or detail_item.get("created_at")
                                if not published:
                                    published = fallback_date(
                                        self.initials,
                                        source + "\0" + title,
                                        candidate=datetime.now().strftime(
                                            "%a, %d %b %Y %H:%M:%S +0000"
                                        ),
                                    )
                                password = f"www.{host}"

                                link = generate_download_link(
                                    shared_state,
                                    title,
                                    source,
                                    0,
                                    password,
                                    item_imdb_id,
                                    self.initials,
                                )

                                releases.append(
                                    {
                                        "details": {
                                            "title": title,
                                            "hostname": self.initials,
                                            "imdb_id": item_imdb_id,
                                            "link": link,
                                            "size": 0,
                                            "date": published,
                                            "source": source,
                                        },
                                        "type": "protected",
                                    }
                                )

                    if "releases" in detail_item and isinstance(
                        detail_item["releases"], list
                    ):
                        release_candidates = detail_item["releases"]
                        if season is not None and episode is not None:
                            exact_episode = []
                            synthesized = []
                            for release in release_candidates:
                                if isinstance(
                                    release, dict
                                ) and _is_exact_episode_title(
                                    release.get("fulltitle"), season, episode
                                ):
                                    exact_episode.append(release)
                                else:
                                    synthesized.append(release)
                            release_candidates = exact_episode + synthesized

                        trace(
                            translate(
                                "Found {count} releases for {uid}",
                                count=len(release_candidates),
                                uid=uid,
                            )
                        )

                        for release in release_candidates:
                            try:
                                release_title = release.get("fulltitle")
                                if not release_title:
                                    continue

                                release_title = html.unescape(release_title)
                                release_title = release_title.replace(" ", ".")

                                episode_candidate = False
                                if season is not None and episode is not None:
                                    candidate_title = _season_episode_title(
                                        release, release_title, season, episode
                                    )
                                    if candidate_title:
                                        release_title = candidate_title
                                        episode_candidate = True

                                if not is_valid_release(
                                    release_title,
                                    search_category,
                                    match_string,
                                    season,
                                    episode,
                                ):
                                    continue

                                # Exact releases keep title deduplication. Synthesized
                                # episode candidates remain distinct per release UID
                                # so another pack can be retried if one is incomplete.
                                if episode_candidate:
                                    synthesized_key = (
                                        release_title,
                                        str(release.get("uid")),
                                    )
                                    duplicate = (
                                        release_title in seen_titles
                                        or synthesized_key in seen_synthesized
                                    )
                                else:
                                    duplicate = release_title in seen_titles
                                if duplicate:
                                    trace(
                                        translate(
                                            "Skipping duplicate release: {release_title}",
                                            release_title=release_title,
                                        )
                                    )
                                    continue

                                if episode_candidate:
                                    seen_synthesized.add(synthesized_key)
                                else:
                                    seen_titles.add(release_title)

                                release_uid = release.get("uid")
                                if release_uid:
                                    query = {"release": release_uid}
                                    if episode_candidate:
                                        query.update(season=season, episode=episode)
                                    release_source = (
                                        site_url(
                                            shared_state,
                                            self.initials,
                                            "detail",
                                            uid=uid,
                                        )
                                        + f"?{urlencode(query)}"
                                    )
                                else:
                                    release_source = source

                                release_published = (
                                    release.get("updated_at")
                                    or release.get("created_at")
                                    or detail_item.get("updated_at")
                                )
                                if not release_published:
                                    release_published = fallback_date(
                                        self.initials,
                                        release_source + "\0" + release_title,
                                        candidate=datetime.now().strftime(
                                            "%a, %d %b %Y %H:%M:%S +0000"
                                        ),
                                    )
                                # WX API reports sizes in bytes.
                                release_size = int(float(release.get("size") or 0))
                                if episode_candidate:
                                    count = int(
                                        release["options"]["episode_count_in_season"]
                                    )
                                    release_size //= count
                                release_size_mb = release_size // (1024 * 1024)
                                password = f"www.{host}"

                                link = generate_download_link(
                                    shared_state,
                                    release_title,
                                    release_source,
                                    release_size_mb,
                                    password,
                                    item_imdb_id,
                                    self.initials,
                                )

                                releases.append(
                                    {
                                        "details": {
                                            "title": release_title,
                                            "hostname": self.initials,
                                            "imdb_id": item_imdb_id,
                                            "link": link,
                                            "size": release_size,
                                            "date": release_published,
                                            "source": release_source,
                                        },
                                        "type": "protected",
                                    }
                                )

                            except Exception as e:
                                debug(translate("Error parsing release: {e}", e=e))
                                continue
                    else:
                        debug(translate("No releases array found for {uid}", uid=uid))

                except Exception as e:
                    debug(translate("Error processing item: {e}", e=e))
                    debug(f"{traceback.format_exc()}")
                    continue

            trace(
                translate(
                    "Returning {count} total releases (deduplicated)",
                    count=len(releases),
                )
            )

        except Exception as e:
            warn(translate("Error in search: {e}", e=e))
            mark_hostname_issue(self.initials, "search", e)

            debug(f"{traceback.format_exc()}")
            return releases

        elapsed_time = time.time() - start_time
        debug(translate("Time taken: {elapsed_time:.2f}s", elapsed_time=elapsed_time))

        if releases:
            clear_hostname_issue(self.initials)
        return releases


def _season_episode_title(release, title, season, episode):
    """Expose a pack candidate; native Hide selection confirms availability at grab."""
    try:
        season, episode = int(season), int(episode)
        count = int((release.get("options") or {}).get("episode_count_in_season", 0))
    except (TypeError, ValueError):
        return None
    if season < 0 or episode <= 0 or episode > count or not release.get("uid"):
        return None
    match = re.search(r"(?i)(?<![a-z0-9])S(\d{1,2})(?![a-z0-9])", title)
    if not match or int(match.group(1)) != season:
        return None
    crypted = release.get("crypted_links") or {}
    hide_available = any(
        isinstance(url, str)
        and (
            urlsplit(url).hostname == "hide.cx"
            or (
                release.get("user_id") in HIDE_CX_MIRROR_USER_IDS
                and urlsplit(url).hostname == "filecrypt.cc"
            )
        )
        for url in crypted.values()
    )
    if not hide_available:
        return None
    return (
        title[: match.start()] + f"S{season:02d}E{episode:02d}" + title[match.end() :]
    )


def _is_exact_episode_title(title, season, episode):
    if not isinstance(title, str):
        return False
    try:
        season, episode = int(season), int(episode)
    except (TypeError, ValueError):
        return False
    return (
        re.search(
            rf"(?i)(?<![a-z0-9])S0*{season}E0*{episode}(?![a-z0-9])",
            title,
        )
        is not None
    )
