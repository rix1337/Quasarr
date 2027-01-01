# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import copy
import re
import time
from datetime import datetime
from html import unescape
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup

from quasarr.constants import (
    CODEC_REGEX,
    FEED_REQUEST_TIMEOUT_SECONDS,
    MOVIE_REGEX,
    RESOLUTION_REGEX,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
    SEASON_EP_REGEX,
    XXX_REGEX,
)
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.hostname_issues import clear_hostname_issue, mark_hostname_issue
from quasarr.providers.imdb_metadata import get_localized_title, get_year
from quasarr.providers.log import debug, info, trace, warn
from quasarr.providers.sessions.bx import (
    _clean_host,
    fetch_via_requests_session,
    invalidate_session,
    retrieve_and_validate_session,
)
from quasarr.providers.utils import (
    generate_download_link,
    get_base_search_category_id,
    is_imdb_id,
    is_valid_release,
    replace_umlauts,
)
from quasarr.search.sources.helpers.search_release import SearchRelease
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.search.sources.templates import site_url
from quasarr.storage.publish_dates import fallback_date

MOVIE_NODES = (156, 146, 148, 144, 150, 145)
SHOW_NODES = (147, 148, 150)
AUDIO_NODES = (137, 138, 139, 136, 140)

FEED_URLS_BY_CAT = {
    SEARCH_CAT_MOVIES: (
        "forum_movies_4k",
        "forum_movies_hd",
        "forum_movies_anim",
        "forum_movies_sd",
        "forum_movies_doku",
        "forum_movies_dvd",
    ),
    SEARCH_CAT_SHOWS: (
        "forum_shows",
        "forum_shows_anim",
        "forum_shows_doku",
    ),
    SEARCH_CAT_MUSIC: (
        "forum_music",
        "forum_music_lossless",
        "forum_audiobooks",
    ),
}

NODES_BY_CAT = {
    SEARCH_CAT_MOVIES: MOVIE_NODES,
    SEARCH_CAT_SHOWS: SHOW_NODES,
    SEARCH_CAT_MUSIC: AUDIO_NODES,
}

_NODE_ID_RE = re.compile(r"\.(\d+)/?$")
_UNREAD_SUFFIX_RE = re.compile(r"/(?:unread|latest)/?$")


def _canonical_thread_url(host: str, href: str) -> str:
    raw = str(href or "").strip()
    if not raw:
        return ""
    if raw.startswith("/"):
        raw = f"https://{host}{raw}"
    parts = urlsplit(raw)
    clean_path = _UNREAD_SUFFIX_RE.sub("/", parts.path)
    return urlunsplit(
        (parts.scheme, parts.netloc, clean_path, parts.query, parts.fragment)
    )


def _extract_clean_title(title_elem) -> str:
    cloned = copy.copy(title_elem)
    for badge in cloned.select("span.label, span.label-append, a.labelLink"):
        badge.decompose()
    text = "".join(cloned.strings)
    return unescape(re.sub(r"\s+", " ", text)).strip()


def _normalize_video_scene_tokens(title: str) -> str:
    title = re.sub(r"\bWEB\s*-\s*DL\b", "WEB-DL", title, flags=re.IGNORECASE)
    title = re.sub(r"\bBLU\s*-\s*RAY\b", "BluRay", title, flags=re.IGNORECASE)
    title = re.sub(r"\bDTS\s*-\s*HD\b", "DTS-HD", title, flags=re.IGNORECASE)
    title = re.sub(r"\bE\s*-\s*AC3\b", "EAC3", title, flags=re.IGNORECASE)
    title = re.sub(
        r"\b(DDP|DD|AAC|AC3)\s*([257])\s+([01])\b",
        r"\1\2.\3",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"\b([HhXx])\s+(26[45])\b", r"\1\2", title)
    return title


def _normalize_title_for_category(title: str, base_category: int) -> str:
    if base_category == SEARCH_CAT_MUSIC:
        return re.sub(r"\s+", " ", title).strip()
    normalized = _normalize_video_scene_tokens(title)
    normalized = re.sub(r"\s*-\s*", "-", normalized)
    normalized = normalized.replace(" ", ".")
    normalized = re.sub(r"\.\-\.", "-", normalized)
    normalized = re.sub(r"\.{2,}", ".", normalized)
    return normalized.strip(".")


def _convert_to_rss_date(iso_date_str, *, fallback=True):
    if not iso_date_str:
        return (
            datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0000") if fallback else None
        )
    try:
        dt_obj = datetime.fromisoformat(iso_date_str)
        return dt_obj.strftime("%a, %d %b %Y %H:%M:%S %z")
    except Exception:
        return (
            datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0000") if fallback else None
        )


def _passes_category_shape(title_normalized: str, base_category: int) -> bool:
    if base_category == SEARCH_CAT_MUSIC:
        return not bool(SEASON_EP_REGEX.search(title_normalized))
    if not (
        RESOLUTION_REGEX.search(title_normalized)
        or CODEC_REGEX.search(title_normalized)
    ):
        return False
    if base_category == SEARCH_CAT_MOVIES:
        return bool(MOVIE_REGEX.match(title_normalized)) and not bool(
            SEASON_EP_REGEX.search(title_normalized)
        )
    if base_category == SEARCH_CAT_SHOWS:
        return bool(SEASON_EP_REGEX.search(title_normalized))
    return False


class Source(AbstractSearchSource):
    initials = "bx"
    language = "de"
    requires_account = True
    supports_imdb = True
    supports_phrase = True
    supported_categories = [
        SEARCH_CAT_MOVIES,
        SEARCH_CAT_MUSIC,
        SEARCH_CAT_SHOWS,
    ]
    requires_login = True
    supports_date_numbering = False

    def feed(
        self, shared_state: shared_state, start_time: float, search_category: str
    ) -> list[SearchRelease]:
        """Parse the category's subforum listings and return recent releases."""
        releases = []
        host = _clean_host(
            shared_state.values["config"]("Hostnames").get(self.initials)
        )
        base_search_category = get_base_search_category_id(search_category)
        url_keys = FEED_URLS_BY_CAT.get(base_search_category)

        if not url_keys:
            warn(
                translate(
                    "Unknown search category: {search_category}",
                    search_category=search_category,
                )
            )
            return releases

        if not host:
            debug(translate("hostname not configured"))
            return releases

        try:
            sess = retrieve_and_validate_session(shared_state)
            if not sess:
                warn(
                    translate("Could not retrieve valid session for {host}", host=host)
                )
                return releases

            seen_urls = set()
            budget_deadline = time.time() + FEED_REQUEST_TIMEOUT_SECONDS

            for url_key in url_keys:
                remaining = budget_deadline - time.time()
                if remaining <= 0:
                    break

                forum_url = site_url(shared_state, self.initials, url_key)
                r = fetch_via_requests_session(
                    shared_state,
                    method="GET",
                    target_url=forum_url,
                    timeout=min(FEED_REQUEST_TIMEOUT_SECONDS, max(1, int(remaining))),
                )

                soup = BeautifulSoup(r.content, "html.parser")
                items = soup.select("div.structItem.structItem--thread")
                if not items:
                    debug(translate("No entries found in Forum"))
                    continue

                for item in items:
                    try:
                        classes = " ".join(item.get("class") or [])
                        if "is-sticky" in classes or item.select_one(
                            ".structItem-status--sticky"
                        ):
                            continue

                        title_elem = item.select_one(
                            'div.structItem-title a[href*="/thema/"]'
                        )
                        if not title_elem:
                            continue

                        raw_title = _extract_clean_title(title_elem)
                        if not raw_title:
                            continue

                        title = _normalize_title_for_category(
                            raw_title, base_search_category
                        )
                        if XXX_REGEX.search(title):
                            continue
                        if not _passes_category_shape(title, base_search_category):
                            continue

                        thread_url = _canonical_thread_url(host, title_elem.get("href"))
                        if not thread_url or thread_url in seen_urls:
                            continue
                        seen_urls.add(thread_url)

                        date_elem = item.select_one(
                            ".structItem-startDate time.u-dt"
                        ) or item.select_one("time.u-dt")
                        iso_date = date_elem.get("datetime", "") if date_elem else ""
                        published = _convert_to_rss_date(iso_date, fallback=False)
                        if published is None:
                            published = fallback_date(
                                self.initials,
                                thread_url + "\0" + title,
                                candidate=_convert_to_rss_date(None),
                            )

                        mb = 0
                        imdb_id = None
                        password = ""

                        link = generate_download_link(
                            shared_state,
                            title,
                            thread_url,
                            mb,
                            password,
                            imdb_id or "",
                            self.initials,
                        )

                        releases.append(
                            {
                                "details": {
                                    "title": title,
                                    "hostname": self.initials,
                                    "imdb_id": imdb_id,
                                    "link": link,
                                    "size": mb * 1024 * 1024,
                                    "date": published,
                                    "source": thread_url,
                                },
                                "type": "protected",
                            }
                        )
                    except Exception as e:
                        debug(translate("error parsing Forum item: {e}", e=e))
                        continue

        except Exception as e:
            warn(translate("Forum feed error: {e}", e=e))
            mark_hostname_issue(self.initials, "feed", e)
            invalidate_session(shared_state)

        elapsed = time.time() - start_time
        debug(translate("Time taken: {elapsed:.2f}s", elapsed=elapsed))

        if releases:
            clear_hostname_issue(self.initials)
        return releases

    def _search_single_page(
        self,
        shared_state,
        host,
        query_string,
        match_search_string,
        next_page_url,
        page_num,
        imdb_id,
        search_category,
        season,
        episode,
    ):
        page_releases = []
        base_search_category = get_base_search_category_id(search_category)
        allowed_nodes = NODES_BY_CAT.get(base_search_category)
        if not allowed_nodes:
            return page_releases, None, ()

        allowed_node_set = set(allowed_nodes)
        clean_query = (
            replace_umlauts(query_string)
            if base_search_category != SEARCH_CAT_MUSIC
            else query_string
        )

        try:
            if page_num == 1:
                search_url = site_url(shared_state, self.initials, "search")
                search_params = [
                    ("search_type", "post"),
                    ("keywords", clean_query),
                    ("c[title_only]", "1"),
                ]
                for node_id in allowed_nodes:
                    search_params.append(("c[nodes][]", str(node_id)))
                search_response = fetch_via_requests_session(
                    shared_state,
                    method="GET",
                    target_url=search_url,
                    get_params=search_params,
                    timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                )
            else:
                if not next_page_url:
                    return page_releases, None, ()
                search_response = fetch_via_requests_session(
                    shared_state,
                    method="GET",
                    target_url=next_page_url,
                    timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                )

            if search_response.status_code != 200:
                debug(
                    translate(
                        "[Page {page_num}] returned status {status_code}",
                        page_num=page_num,
                        status_code=search_response.status_code,
                    )
                )
                return page_releases, None, ()

            soup = BeautifulSoup(search_response.text, "html.parser")
            next_link_elem = soup.select_one("a.pageNav-jump--next")
            next_href = next_link_elem.get("href", "") if next_link_elem else ""
            if next_href.startswith("/"):
                next_href = f"https://{host}{next_href}"

            result_items = soup.select("li.block-row")
            if not result_items:
                trace(translate("[Page {page_num}] found 0 results", page_num=page_num))
                return page_releases, None, ()

            trace(
                translate(
                    "[Page {page_num}] found {count} results",
                    page_num=page_num,
                    count=len(result_items),
                )
            )

            raw_page_signature = []
            for item in result_items:
                title_elem = item.select_one("h3.contentRow-title a")
                raw_page_signature.append(
                    (title_elem.get("href") if title_elem else "")
                    or re.sub(r"\s+", " ", item.get_text(" ", strip=True))[:80]
                )
            raw_page_signature = tuple(raw_page_signature)

            for item in result_items:
                try:
                    forum_link = item.select_one('.contentRow-minor a[href*="/forum/"]')
                    if forum_link:
                        node_match = _NODE_ID_RE.search(forum_link.get("href", ""))
                        if (
                            node_match
                            and int(node_match.group(1)) not in allowed_node_set
                        ):
                            continue

                    title_elem = item.select_one("h3.contentRow-title a")
                    if not title_elem:
                        continue

                    label_minor = item.select_one(".contentRow-minor .label")
                    if (
                        label_minor
                        and "suche" in label_minor.get_text(strip=True).lower()
                    ):
                        continue

                    raw_title = _extract_clean_title(title_elem)
                    if not raw_title:
                        continue

                    title_normalized = _normalize_title_for_category(
                        raw_title, base_search_category
                    )

                    if base_search_category != SEARCH_CAT_MUSIC:
                        if not (
                            RESOLUTION_REGEX.search(title_normalized)
                            or CODEC_REGEX.search(title_normalized)
                        ):
                            continue

                    if (
                        XXX_REGEX.search(title_normalized)
                        and "xxx" not in match_search_string.lower()
                    ):
                        continue

                    if not is_valid_release(
                        title_normalized,
                        search_category,
                        match_search_string,
                        season,
                        episode,
                    ):
                        continue

                    thread_url = _canonical_thread_url(host, title_elem.get("href"))
                    if not thread_url:
                        continue

                    date_elem = item.select_one("time.u-dt")
                    iso_date = date_elem.get("datetime", "") if date_elem else ""
                    published = _convert_to_rss_date(iso_date, fallback=False)
                    if published is None:
                        published = fallback_date(
                            self.initials,
                            thread_url + "\0" + title_normalized,
                            candidate=_convert_to_rss_date(None),
                        )

                    mb = 0
                    password = ""
                    link = generate_download_link(
                        shared_state,
                        title_normalized,
                        thread_url,
                        mb,
                        password,
                        imdb_id or "",
                        self.initials,
                    )

                    page_releases.append(
                        {
                            "details": {
                                "title": title_normalized,
                                "hostname": self.initials,
                                "imdb_id": imdb_id,
                                "link": link,
                                "size": mb * 1024 * 1024,
                                "date": published,
                                "source": thread_url,
                            },
                            "type": "protected",
                        }
                    )
                except Exception as e:
                    debug(
                        translate(
                            "[Page {page_num}] error parsing item: {e}",
                            page_num=page_num,
                            e=e,
                        )
                    )

            return page_releases, next_href or None, raw_page_signature

        except Exception as e:
            warn(translate("[Page {page_num}] error: {e}", page_num=page_num, e=e))
            mark_hostname_issue(self.initials, "search", e)
            return page_releases, None, ()

    def search(
        self,
        shared_state: shared_state,
        start_time: float,
        search_category: str,
        search_string: str = "",
        season: int = None,
        episode: int = None,
    ) -> list[SearchRelease]:
        """Search BX subforum nodes with sequential pagination."""
        releases = []
        host = _clean_host(
            shared_state.values["config"]("Hostnames").get(self.initials)
        )
        if not host:
            debug(translate("hostname not configured"))
            return releases

        imdb_id = is_imdb_id(search_string)
        candidate_queries = []
        match_title = search_string

        if imdb_id:
            title = get_localized_title(shared_state, imdb_id, "de", search_category)
            if not title:
                info(translate("no title for IMDb {imdb_id}", imdb_id=imdb_id))
                return releases
            title = unescape(title)
            match_title = title
            if not season:
                if year := get_year(imdb_id):
                    candidate_queries.append(f"{title} {year}")
            candidate_queries.append(title)
        else:
            search_string = unescape(search_string)
            match_title = search_string
            candidate_queries = [search_string]

        max_search_duration = 7

        trace(
            translate(
                "Starting sequential paginated search for '{search_string}' (Season: {season}, Episode: {episode}) - max {max_search_duration}s",
                search_string=match_title,
                season=season,
                episode=episode,
                max_search_duration=max_search_duration,
            )
        )

        try:
            sess = retrieve_and_validate_session(shared_state)
            if not sess:
                warn(
                    translate("Could not retrieve valid session for {host}", host=host)
                )
                return releases

            search_start_time = time.time()
            seen_keys = set()

            for query_index, current_query in enumerate(candidate_queries):
                if query_index > 0 and releases:
                    break

                next_page_url = None
                page_num = 0
                seen_page_signatures = set()

                while (time.time() - search_start_time) < max_search_duration:
                    page_num += 1
                    page_releases, next_href, raw_signature = self._search_single_page(
                        shared_state,
                        host,
                        current_query,
                        match_title,
                        next_page_url,
                        page_num,
                        imdb_id,
                        search_category,
                        season,
                        episode,
                    )

                    if raw_signature and raw_signature in seen_page_signatures:
                        trace(
                            translate(
                                "[Page {page_num}] duplicate page detected, stopping",
                                page_num=page_num,
                            )
                        )
                        break
                    if raw_signature:
                        seen_page_signatures.add(raw_signature)

                    for release in page_releases:
                        dedupe_key = (
                            release["details"]["source"],
                            release["details"]["title"].strip().casefold(),
                        )
                        if dedupe_key not in seen_keys:
                            seen_keys.add(dedupe_key)
                            releases.append(release)

                    trace(
                        translate(
                            "[Page {page_num}] completed with {count} valid releases",
                            page_num=page_num,
                            count=len(page_releases),
                        )
                    )

                    if not page_releases:
                        trace(
                            translate(
                                "[Page {page_num}] returned 0 valid results, stopping pagination",
                                page_num=page_num,
                            )
                        )
                        break
                    if not next_href:
                        break
                    next_page_url = next_href

        except Exception as e:
            info(translate("search error: {e}", e=e))
            mark_hostname_issue(self.initials, "search", e)
            invalidate_session(shared_state)

        trace(
            translate(
                "FINAL - Found {count} valid releases - providing to {search_category}",
                count=len(releases),
                search_category=search_category,
            )
        )

        elapsed = time.time() - start_time
        debug(translate("Time taken: {elapsed:.2f}s", elapsed=elapsed))

        if releases:
            clear_hostname_issue(self.initials)
        return releases
