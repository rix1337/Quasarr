# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import copy
import re
import time
from datetime import datetime
from html import unescape
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup, NavigableString

from quasarr.constants import (
    CODEC_REGEX,
    FEED_REQUEST_TIMEOUT_SECONDS,
    MOVIE_REGEX,
    RESOLUTION_REGEX,
    SEARCH_CAT_BOOKS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
    SEASON_EP_REGEX,
    SHARE_HOSTERS_LOWERCASE,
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
BOOK_NODES = (130, 129, 172)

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
    SEARCH_CAT_BOOKS: (
        "forum_books",
        "forum_books_dauerangebote",
    ),
}

NODES_BY_CAT = {
    SEARCH_CAT_MOVIES: MOVIE_NODES,
    SEARCH_CAT_SHOWS: SHOW_NODES,
    SEARCH_CAT_MUSIC: AUDIO_NODES,
    SEARCH_CAT_BOOKS: BOOK_NODES,
}

_NODE_ID_RE = re.compile(r"\.(\d+)/?$")
_UNREAD_SUFFIX_RE = re.compile(r"/(?:unread|latest)/?$")
_REPLY_POST_PATH_RE = re.compile(r"/post-(\d+)/?$", re.IGNORECASE)
_ANNUAL_THREAD_KEYWORDS = (
    "jahresthema",
    "sammelthema",
    "sammelthread",
    "jahrgang",
    "multipack",
)
_BUNDLE_KEYWORDS = (
    "paket",
    "bundle",
    "multipack",
    "sammelpaket",
    "tagespresse",
    "zeitschriften",
    "konvolut",
    "sammlung",
    "komplett",
    "diverse",
    "mix",
)
_BUNDLE_KEYWORD_RE = re.compile(
    r"(?:paket|bundle|multipack|sammelpaket|tagespresse|zeitschriften|konvolut|sammlung|komplett|\bdiverse\b|\bmix\b)",
    re.IGNORECASE,
)
_AFFILIATE_PATH_RE = re.compile(r"^/free\d+(?:\.html)?/?$", re.IGNORECASE)
_MAX_SEARCH_PAGES = 5
_MAX_REPLY_INSPECTIONS = 4
_EMPTY_URL = urlsplit("")


def _safe_urlsplit(url: str):
    try:
        return urlsplit(str(url or ""))
    except ValueError:
        return _EMPTY_URL


def _canonical_thread_url(host: str, href: str) -> str:
    raw = str(href or "").strip()
    if not raw:
        return ""
    if raw.startswith("/"):
        raw = f"https://{host}{raw}"
    parts = _safe_urlsplit(raw)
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


def _normalize_title_for_arr(title: str) -> str:
    normalized = re.sub(r"\s*[\u2013\u2014-]\s*", "-", title)
    normalized = normalized.replace(" ", ".")
    normalized = re.sub(r"\.\-\.", "-", normalized)
    normalized = re.sub(r"\.{2,}", ".", normalized)
    return normalized.strip(".")


def _normalize_title_for_category(title: str, base_category: int) -> str:
    if base_category == SEARCH_CAT_MUSIC:
        return re.sub(r"\s+", " ", title).strip()
    if base_category == SEARCH_CAT_BOOKS:
        return _normalize_title_for_arr(title)
    return _normalize_title_for_arr(_normalize_video_scene_tokens(title))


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


def _has_annual_thread_keyword(raw_title: str) -> bool:
    lowered = str(raw_title or "").lower()
    return any(keyword in lowered for keyword in _ANNUAL_THREAD_KEYWORDS)


def _has_disallowed_bundle_keyword(text: str, search_string: str = "") -> bool:
    lowered_text = replace_umlauts(unescape(str(text or ""))).lower()
    lowered_query = replace_umlauts(unescape(str(search_string or ""))).lower()
    for match in _BUNDLE_KEYWORD_RE.finditer(lowered_text):
        token = match.group(0).strip()
        if token and token not in lowered_query:
            return True
    return False


def _passes_category_shape(
    title_normalized: str, base_category: int, raw_title: str = ""
) -> bool:
    if base_category == SEARCH_CAT_BOOKS:
        if _has_annual_thread_keyword(raw_title or title_normalized):
            return False
        return not bool(SEASON_EP_REGEX.search(title_normalized))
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
        SEARCH_CAT_BOOKS,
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
                        if not _passes_category_shape(
                            title, base_search_category, raw_title=raw_title
                        ):
                            continue
                        if (
                            base_search_category == SEARCH_CAT_BOOKS
                            and _has_disallowed_bundle_keyword(raw_title)
                        ):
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
        *,
        title_only=True,
    ):
        page_releases = []
        base_search_category = get_base_search_category_id(search_category)
        allowed_nodes = NODES_BY_CAT.get(base_search_category)
        if not allowed_nodes:
            return page_releases, None, ()

        allowed_node_set = set(allowed_nodes)
        clean_query = (
            replace_umlauts(query_string)
            if base_search_category not in (SEARCH_CAT_BOOKS, SEARCH_CAT_MUSIC)
            else query_string
        )

        try:
            if page_num == 1:
                search_url = site_url(shared_state, self.initials, "search")
                search_params = [
                    ("search_type", "post"),
                    ("keywords", clean_query),
                ]
                if title_only:
                    search_params.append(("c[title_only]", "1"))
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

            reply_inspections = 0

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

                    thread_url = _canonical_thread_url(host, title_elem.get("href"))
                    if not thread_url:
                        continue

                    if title_only and _is_expandable_annual_thread(
                        raw_title, match_search_string, base_search_category
                    ):
                        page_releases.extend(
                            _expand_jahresthema_thread_releases(
                                shared_state,
                                host,
                                thread_url,
                                match_search_string,
                                imdb_id,
                                self.initials,
                                search_category,
                                thread_title=raw_title,
                            )
                        )
                        continue

                    # Post-body fallback mode: inspect reply hits (/post-<id>) so
                    # releases posted inside multi-page collection threads or
                    # reply reuploads resolve straight to the reply post.
                    if not title_only:
                        reply_match = _REPLY_POST_PATH_RE.search(
                            _safe_urlsplit(thread_url).path
                        )
                        if not reply_match:
                            continue
                        if reply_inspections >= _MAX_REPLY_INSPECTIONS:
                            continue
                        reply_inspections += 1
                        reply_release = _release_from_reply_search_hit(
                            shared_state,
                            host,
                            thread_url,
                            raw_title,
                            match_search_string,
                            imdb_id,
                            self.initials,
                            search_category,
                            base_search_category,
                            season,
                            episode,
                        )
                        if reply_release:
                            page_releases.append(reply_release)
                        continue

                    title_normalized = _normalize_title_for_category(
                        raw_title, base_search_category
                    )

                    if (
                        base_search_category == SEARCH_CAT_BOOKS
                        and _has_disallowed_bundle_keyword(
                            raw_title, match_search_string
                        )
                    ):
                        continue

                    if base_search_category not in (
                        SEARCH_CAT_BOOKS,
                        SEARCH_CAT_MUSIC,
                    ):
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

                while (
                    page_num < _MAX_SEARCH_PAGES
                    and (time.time() - search_start_time) < max_search_duration
                ):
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
                        title_only=True,
                    )

                    if not raw_signature:
                        break
                    if raw_signature in seen_page_signatures:
                        trace(
                            translate(
                                "[Page {page_num}] duplicate page detected, stopping",
                                page_num=page_num,
                            )
                        )
                        break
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

                    # Continue following next_href even when page_releases is empty,
                    # because earlier search pages may contain filtered rows while a
                    # valid release sits on a subsequent page.
                    if not next_href:
                        break
                    next_page_url = next_href

            # Fallback to post-body search when title-only search yielded no
            # matches so releases living in replies of collection threads or
            # reply reuploads are discovered and pinned directly to their post.
            if (
                not releases
                and candidate_queries
                and (time.time() - search_start_time) < max_search_duration
            ):
                reply_releases, _, _ = self._search_single_page(
                    shared_state,
                    host,
                    candidate_queries[-1],
                    match_title,
                    None,
                    1,
                    imdb_id,
                    search_category,
                    season,
                    episode,
                    title_only=False,
                )
                for release in reply_releases:
                    dedupe_key = (
                        release["details"]["source"],
                        release["details"]["title"].strip().casefold(),
                    )
                    if dedupe_key not in seen_keys:
                        seen_keys.add(dedupe_key)
                        releases.append(release)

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


def _is_expandable_annual_thread(title, search_string, base_search_category):
    if base_search_category != SEARCH_CAT_BOOKS:
        return False

    title_text = str(title or "")
    if not _has_annual_thread_keyword(title_text):
        return False
    if _has_disallowed_bundle_keyword(title_text, search_string):
        return False

    title_years = set(re.findall(r"\b(?:19|20)\d{2}\b", title_text))
    query_years = set(re.findall(r"\b(?:19|20)\d{2}\b", str(search_string or "")))
    current_year = str(datetime.now().year)

    if query_years:
        if title_years and not (query_years & title_years):
            return False
    elif title_years and current_year not in title_years:
        return False

    return _magazine_title_matches(search_string, title_text)


def _magazine_title_matches(search_string, title):
    search_tokens = set(_magazine_match_tokens(search_string))
    title_tokens = set(_magazine_match_tokens(title))

    if not search_tokens or not title_tokens:
        return False

    return search_tokens.issubset(title_tokens)


def _magazine_match_tokens(text):
    text = replace_umlauts(unescape(str(text or ""))).lower()
    text = re.sub(r"\bc\s*['`\u00b4\u2019]?\s*t\b", "ct", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)

    ignored = {
        "aktuell",
        "aktuelle",
        "ausgabe",
        "das",
        "der",
        "die",
        "diverse",
        "einzeln",
        "inkl",
        "jahresarchiven",
        "jahresthema",
        "jahrgang",
        "ladbar",
        "magazin",
        "magazine",
        "multipack",
        "nachrichtenmagazin",
        "sammelthema",
        "sammelthread",
        "the",
        "update",
        "zeitschrift",
    }

    tokens = []
    for token in text.split():
        if token in ignored:
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", token):
            continue
        tokens.append(token)

    return tokens


def _expand_jahresthema_thread_releases(
    shared_state,
    host,
    thread_url,
    search_string,
    imdb_id,
    source_key,
    search_category,
    *,
    thread_title="",
):
    releases = []
    seen = set()
    thread_years = re.findall(r"\b(?:19|20)\d{2}\b", str(thread_title or thread_url))
    default_year = int(thread_years[0]) if thread_years else datetime.now().year

    try:
        first_page = _fetch_thread_page(shared_state, thread_url)
        if first_page is None:
            return releases

        last_page = _extract_last_thread_page(first_page.text)
        start_page = max(1, last_page - 4)

        page_responses = {}
        if start_page == 1:
            page_responses[1] = first_page

        for page_num in range(start_page, last_page + 1):
            response = page_responses.get(page_num)
            page_url = _thread_page_url(thread_url, page_num)
            if response is None:
                response = _fetch_thread_page(shared_state, page_url)
            if response is None:
                continue

            soup = BeautifulSoup(response.text, "html.parser")
            for post in soup.select("article.message--post"):
                for release in _releases_from_jahresthema_post(
                    shared_state,
                    host,
                    post,
                    page_url,
                    search_string,
                    imdb_id,
                    source_key,
                    search_category,
                    default_year=default_year,
                ):
                    dedupe_key = release["details"]["title"].strip().casefold()
                    if dedupe_key in seen:
                        continue
                    seen.add(dedupe_key)
                    releases.append(release)

    except Exception as e:
        debug(
            translate(
                "error expanding Jahresthema thread {thread_url}: {e}",
                thread_url=thread_url,
                e=e,
            )
        )

    if releases:
        trace(
            translate(
                "Expanded Jahresthema thread {thread_url} into {count} issues",
                thread_url=thread_url,
                count=len(releases),
            )
        )
    return releases


def _fetch_thread_page(shared_state, page_url):
    response = fetch_via_requests_session(
        shared_state,
        method="GET",
        target_url=page_url,
        timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        debug(
            translate(
                "Jahresthema page returned status {status_code}: {page_url}",
                status_code=response.status_code,
                page_url=page_url,
            )
        )
        return None
    return response


def _extract_last_thread_page(html):
    soup = BeautifulSoup(html, "html.parser")
    page_numbers = [1]

    for element in soup.select("a.pageNav-page, .pageNav-main a, a.pageNav-jump"):
        text = element.get_text(" ", strip=True)
        if text.isdigit():
            page_numbers.append(int(text))

        href = element.get("href", "")
        match = re.search(r"(?:/page-|[?&]page=)(\d+)", href)
        if match:
            page_numbers.append(int(match.group(1)))

    jump_input = soup.select_one("input.js-pageJumpPage[max]")
    if jump_input and str(jump_input.get("max", "")).isdigit():
        page_numbers.append(int(jump_input["max"]))

    return max(page_numbers)


def _thread_page_url(thread_url, page_num):
    split_url = _safe_urlsplit(thread_url)
    path = re.sub(r"/page-\d+/?$", "", split_url.path.rstrip("/"))
    if page_num > 1:
        path = f"{path}/page-{page_num}"

    return urlunsplit(
        (
            split_url.scheme,
            split_url.netloc,
            path,
            split_url.query,
            "",
        )
    )


_PUBLICATION_NOISE_TOKENS = {
    "ab",
    "am",
    "april",
    "aug",
    "august",
    "dec",
    "december",
    "deutsch",
    "dez",
    "dezember",
    "english",
    "englisch",
    "feb",
    "februar",
    "february",
    "german",
    "heft",
    "im",
    "in",
    "issue",
    "jan",
    "januar",
    "january",
    "jul",
    "juli",
    "july",
    "jun",
    "juni",
    "june",
    "maerz",
    "mai",
    "mar",
    "marz",
    "may",
    "no",
    "nov",
    "november",
    "nr",
    "oct",
    "october",
    "okt",
    "oktober",
    "pages",
    "pdf",
    "retail",
    "seiten",
    "sep",
    "sept",
    "september",
    "true",
    "vol",
    "vom",
    "zum",
    "zur",
}


def _publication_tokens(text):
    tokens = []
    for tok in _magazine_match_tokens(text):
        if tok in _PUBLICATION_NOISE_TOKENS:
            continue
        if tok.isdigit():
            continue
        tokens.append(tok)
    return tokens


def _is_foreign_publication_heading(heading_text, search_string):
    query_tokens = set(_magazine_match_tokens(search_string))
    pub_tokens = set(_publication_tokens(heading_text))
    if not pub_tokens or not query_tokens:
        return False
    return not query_tokens.issubset(pub_tokens)


def _looks_like_issue_heading_structure(title, search_string):
    if not title or len(title) < 3 or len(title) > 180:
        return False

    title_lower = title.lower()
    if title_lower in {
        "ddownload",
        "download",
        "filecrypt",
        "keeplinks",
        "mirror",
        "nitroflare",
        "rapidgator",
        "turbobit",
    }:
        return False
    if re.search(r"(?:filecrypt|hide|keeplinks|tolink)\.", title_lower):
        return False

    if re.search(
        r"\b(?:download|mirror|passwort|password|size|groesse|grosse|gr\u00f6\u00dfe|gr\u00f6sse|mb|gb)\b",
        replace_umlauts(title_lower),
    ):
        return False

    normalized_title = replace_umlauts(title_lower)
    has_issue_marker = re.search(
        r"\b(?:nr|no|issue|ausgabe|heft)\.?\s*\d{1,3}(?:\s*[-/]\s*\d{2,4})?\b",
        normalized_title,
        re.IGNORECASE,
    )
    has_year = re.search(r"\b(?:19|20)\d{2}\b", title)
    has_date_context = _has_issue_date_context(normalized_title)
    has_magazine = _magazine_title_matches(search_string, title)
    is_pure_issue_heading = bool(has_issue_marker and not _publication_tokens(title))

    return bool(
        is_pure_issue_heading
        or (has_magazine and (has_issue_marker or has_date_context))
        or (has_issue_marker and (has_year or has_date_context or has_magazine))
        or (has_date_context and (has_magazine or has_issue_marker))
    )


def _looks_like_publication_bundle_entry(text):
    cleaned = _clean_issue_title(text)
    if not cleaned or len(cleaned) < 3 or len(cleaned) > 180:
        return False
    lowered = replace_umlauts(cleaned.lower())
    if lowered in {
        "ddownload",
        "download",
        "filecrypt",
        "keeplinks",
        "mirror",
        "nitroflare",
        "rapidgator",
        "turbobit",
    }:
        return False
    if re.search(
        r"\b(?:download|mirror|passwort|password|size|groesse|grosse|mb|gb)\b",
        lowered,
    ):
        return False
    if not _publication_tokens(cleaned):
        return False
    has_issue_marker = bool(
        re.search(
            r"\b(?:nr|no|issue|ausgabe|heft)\.?\s*\d{1,3}(?:\s*[-/]\s*\d{2,4})?\b",
            lowered,
            re.IGNORECASE,
        )
    )
    has_year = bool(re.search(r"\b(?:19|20)\d{2}\b", cleaned))
    has_date_context = _has_issue_date_context(lowered)
    return has_date_context or has_issue_marker or has_year


def _count_foreign_publication_entries(soup, search_string):
    foreign_entries = set()
    for elem in soup.find_all(["h1", "h2", "h3", "h4", "strong", "b"]):
        if elem.find_parent("a") or elem.find_parent(class_="bbCodeSpoiler"):
            continue
        cleaned = _clean_issue_title(elem.get_text(" ", strip=True))
        if _looks_like_publication_bundle_entry(
            cleaned
        ) and _is_foreign_publication_heading(cleaned, search_string):
            foreign_entries.add(cleaned.casefold())

    for text_node in soup.find_all(string=True):
        parent = getattr(text_node, "parent", None)
        if parent and (
            parent.name in ("script", "style", "a")
            or parent.find_parent("a")
            or parent.find_parent(class_="bbCodeSpoiler")
        ):
            continue
        for raw_line in str(text_node).splitlines():
            cleaned = _clean_issue_title(raw_line)
            if _looks_like_publication_bundle_entry(
                cleaned
            ) and _is_foreign_publication_heading(cleaned, search_string):
                foreign_entries.add(cleaned.casefold())

    return len(foreign_entries)


def _is_multi_publication_pdf_bundle(soup, search_string):
    pdf_names = []
    for link in soup.find_all("a", href=True):
        href = link.get("href", "").strip()
        path = _safe_urlsplit(href).path or ""
        if path.lower().endswith(".pdf"):
            pdf_names.append(path.rsplit("/", 1)[-1][:-4])
        link_text = link.get_text(" ", strip=True)
        if link_text.lower().endswith(".pdf"):
            pdf_names.append(link_text[:-4])

    for url in re.findall(r"https?://[^\s<>'\"]+\.pdf\b", str(soup), re.IGNORECASE):
        path = _safe_urlsplit(url).path or ""
        if path.lower().endswith(".pdf"):
            pdf_names.append(path.rsplit("/", 1)[-1][:-4])

    if len(pdf_names) < 3:
        return False

    distinct_pub_sets = set()
    foreign_pdf_count = 0
    for name in pdf_names:
        cleaned = re.sub(r"[._-]+", " ", unescape(name))
        cleaned = re.sub(
            r"\b(?:part|teil|vol|volume|cd|disc)\s*\d+\b",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )
        pub_tokens = frozenset(_publication_tokens(cleaned))
        if not pub_tokens:
            continue
        distinct_pub_sets.add(pub_tokens)
        if _is_foreign_publication_heading(cleaned, search_string):
            foreign_pdf_count += 1

    query_tokens = set(_magazine_match_tokens(search_string))
    if query_tokens:
        return foreign_pdf_count >= 2 or (
            foreign_pdf_count >= 1 and len(distinct_pub_sets) >= 3
        )
    return len(distinct_pub_sets) >= 3 or foreign_pdf_count >= 2


def _extract_issue_slices_from_post(post, search_string):
    content = _own_message_content(post)
    headings = []
    heading_ids = set()

    for elem in content.find_all(["h1", "h2", "h3", "h4", "strong", "b"]):
        if any(id(parent) in heading_ids for parent in elem.parents):
            continue
        if elem.find_parent("a") or elem.find_parent(class_="bbCodeSpoiler"):
            continue
        candidate = _clean_issue_title(elem.get_text(" ", strip=True))
        if _looks_like_issue_heading_structure(candidate, search_string):
            headings.append((elem, candidate))
            heading_ids.add(id(elem))

    if headings:
        if len(headings) == 1:
            return [(headings[0][1], content)]

        heading_index_by_id = {id(elem): idx for idx, (elem, _) in enumerate(headings)}
        slice_chunks = [[] for _ in headings]
        current_idx = None

        def descendant_heading_indices(node):
            if not hasattr(node, "find_all"):
                return []
            found = []
            if id(node) in heading_index_by_id:
                found.append(heading_index_by_id[id(node)])
            for child_h in node.find_all(["h1", "h2", "h3", "h4", "strong", "b"]):
                idx = heading_index_by_id.get(id(child_h))
                if idx is not None and idx not in found:
                    found.append(idx)
            return found

        def walk(node):
            nonlocal current_idx
            for child in list(getattr(node, "children", [])):
                if isinstance(child, NavigableString):
                    if current_idx is not None:
                        slice_chunks[current_idx].append(str(child))
                    continue
                child_id = id(child)
                if child_id in heading_index_by_id:
                    current_idx = heading_index_by_id[child_id]
                    slice_chunks[current_idx].append(str(child))
                    continue
                indices = descendant_heading_indices(child)
                if len(indices) > 1 or (
                    len(indices) == 1
                    and getattr(child, "name", None)
                    not in ("h1", "h2", "h3", "h4", "strong", "b")
                ):
                    walk(child)
                    continue
                if len(indices) == 1:
                    current_idx = indices[0]
                    slice_chunks[current_idx].append(str(child))
                    continue
                if current_idx is not None:
                    slice_chunks[current_idx].append(str(child))

        walk(content)
        return [
            (heading_text, BeautifulSoup("".join(chunks), "html.parser"))
            for (_, heading_text), chunks in zip(headings, slice_chunks, strict=True)
        ]

    # Plain-text line fallback when no h1..h4/strong/b headings exist.
    line_headings = []
    for line in content.get_text("\n", strip=True).splitlines():
        candidate = _clean_issue_title(line)
        if _looks_like_issue_heading_structure(candidate, search_string):
            line_headings.append(candidate)

    if not line_headings:
        return []
    if len(line_headings) == 1:
        return [(line_headings[0], content)]

    slice_chunks = [[] for _ in line_headings]
    current_idx = None

    def walk_lines(node):
        nonlocal current_idx
        for child in list(getattr(node, "children", [])):
            if isinstance(child, NavigableString):
                for raw_part in str(child).splitlines(keepends=True):
                    cleaned = _clean_issue_title(raw_part)
                    if (
                        cleaned
                        and _looks_like_issue_heading_structure(cleaned, search_string)
                        and (
                            current_idx is None or current_idx + 1 < len(line_headings)
                        )
                    ):
                        next_idx = 0 if current_idx is None else current_idx + 1
                        if line_headings[next_idx] == cleaned:
                            current_idx = next_idx
                    if current_idx is not None:
                        slice_chunks[current_idx].append(raw_part)
                continue
            if getattr(child, "name", None) in ("a", "br", "hr", "img"):
                if current_idx is not None:
                    slice_chunks[current_idx].append(str(child))
                continue
            child_text = child.get_text("\n", strip=True)
            has_heading_inside = any(
                _looks_like_issue_heading_structure(
                    _clean_issue_title(ln), search_string
                )
                for ln in child_text.splitlines()
            )
            if has_heading_inside:
                walk_lines(child)
            elif current_idx is not None:
                slice_chunks[current_idx].append(str(child))

    walk_lines(content)
    return [
        (heading_text, BeautifulSoup("".join(chunks), "html.parser"))
        for heading_text, chunks in zip(line_headings, slice_chunks, strict=True)
    ]


def _releases_from_jahresthema_post(
    shared_state,
    host,
    post,
    page_url,
    search_string,
    imdb_id,
    source_key,
    search_category,
    *,
    default_year=None,
) -> list[SearchRelease]:
    post_url = _post_url(page_url, post)
    if not _safe_urlsplit(post_url).fragment:
        return []

    own_content = _own_message_content(post)
    slices = _extract_issue_slices_from_post(post, search_string)
    if not slices:
        return []

    fallback_year = default_year or datetime.now().year
    date_elem = post.select_one("time.u-dt")
    iso_date = date_elem.get("datetime", "") if date_elem else ""
    published = _convert_to_rss_date(iso_date, fallback=False)

    if len(slices) == 1:
        heading_text, slice_soup = slices[0]
        if _count_foreign_publication_entries(own_content, search_string) >= 1:
            return []
        if _is_multi_publication_pdf_bundle(own_content, search_string):
            return []
        if _is_foreign_publication_heading(heading_text, search_string):
            return []
        if not _looks_like_issue_title(heading_text, search_string):
            return []
        if not _post_contains_supported_download(post):
            return []

        issue_title = _complete_issue_title(heading_text, search_string, fallback_year)
        title_normalized = _normalize_title_for_arr(issue_title)
        if not is_valid_release(title_normalized, search_category, search_string):
            return []

        pub_date = published or fallback_date(
            source_key,
            post_url + "\0" + title_normalized,
            candidate=_convert_to_rss_date(None),
        )
        mb = _extract_size_mb_from_post(slice_soup) or _extract_size_mb_from_post(post)
        link = generate_download_link(
            shared_state,
            title_normalized,
            post_url,
            mb,
            "",
            imdb_id or "",
            source_key,
        )
        return [
            {
                "details": {
                    "title": title_normalized,
                    "hostname": source_key,
                    "imdb_id": imdb_id,
                    "link": link,
                    "size": mb * 1024 * 1024,
                    "date": pub_date,
                    "source": post_url,
                },
                "type": "protected",
            }
        ]

    slices_with_links = sum(
        1 for _, s_soup in slices if _post_contains_supported_download(s_soup)
    )
    has_foreign_publication = any(
        _is_foreign_publication_heading(h, search_string) for h, _ in slices
    ) or (_count_foreign_publication_entries(own_content, search_string) >= 1)
    if slices_with_links <= 1 and (
        has_foreign_publication
        or _is_multi_publication_pdf_bundle(own_content, search_string)
    ):
        return []

    shared_footer_mode = (
        slices_with_links <= 1
        and not has_foreign_publication
        and _post_contains_supported_download(post)
    )

    releases: list[SearchRelease] = []
    seen_titles = set()
    for heading_text, slice_soup in slices:
        if _is_foreign_publication_heading(heading_text, search_string):
            continue
        if not _looks_like_issue_title(heading_text, search_string):
            continue
        if not shared_footer_mode and (
            not _post_contains_supported_download(slice_soup)
            or _is_multi_publication_pdf_bundle(slice_soup, search_string)
        ):
            continue

        issue_title = _complete_issue_title(heading_text, search_string, fallback_year)
        title_normalized = _normalize_title_for_arr(issue_title)
        dedupe_key = title_normalized.strip().casefold()
        if dedupe_key in seen_titles:
            continue
        if not is_valid_release(title_normalized, search_category, search_string):
            continue
        seen_titles.add(dedupe_key)

        pub_date = published or fallback_date(
            source_key,
            post_url + "\0" + title_normalized,
            candidate=_convert_to_rss_date(None),
        )
        mb = _extract_size_mb_from_post(slice_soup)
        link = generate_download_link(
            shared_state,
            title_normalized,
            post_url,
            mb,
            "",
            imdb_id or "",
            source_key,
        )
        releases.append(
            {
                "details": {
                    "title": title_normalized,
                    "hostname": source_key,
                    "imdb_id": imdb_id,
                    "link": link,
                    "size": mb * 1024 * 1024,
                    "date": pub_date,
                    "source": post_url,
                },
                "type": "protected",
            }
        )

    return releases


def _release_from_jahresthema_post(
    shared_state,
    host,
    post,
    page_url,
    search_string,
    imdb_id,
    source_key,
    search_category,
    *,
    default_year=None,
):
    releases = _releases_from_jahresthema_post(
        shared_state,
        host,
        post,
        page_url,
        search_string,
        imdb_id,
        source_key,
        search_category,
        default_year=default_year,
    )
    return releases[0] if releases else None


def _release_from_reply_search_hit(
    shared_state,
    host,
    reply_url,
    thread_title,
    match_search_string,
    imdb_id,
    source_key,
    search_category,
    base_search_category,
    season,
    episode,
):
    reply_match = _REPLY_POST_PATH_RE.search(_safe_urlsplit(reply_url).path)
    if not reply_match:
        return None
    target_post_id = f"post-{reply_match.group(1)}"

    response = _fetch_thread_page(shared_state, reply_url)
    if response is None:
        return None

    soup = BeautifulSoup(response.text, "html.parser")
    target_post = None
    for post in soup.select("article.message--post"):
        candidates = {
            str(post.get("data-content") or "").strip().lstrip("#").lower(),
            re.sub(
                r"^js-",
                "",
                str(post.get("id") or "").strip().lstrip("#").lower(),
            ),
        }
        if target_post_id in candidates:
            target_post = post
            break

    if target_post is None or not _post_contains_supported_download(target_post):
        return None

    resolved_page_url = _safe_urlsplit(response.url or reply_url)
    clean_page_url = urlunsplit(
        (
            resolved_page_url.scheme,
            resolved_page_url.netloc,
            resolved_page_url.path,
            resolved_page_url.query,
            "",
        )
    )
    pinned_url = _post_url(clean_page_url, target_post)

    candidate_titles = _candidate_titles_from_reply_post(
        target_post, thread_title, base_search_category
    )
    chosen_title = None
    for candidate in candidate_titles:
        normalized = _normalize_title_for_category(candidate, base_search_category)
        if base_search_category not in (SEARCH_CAT_BOOKS, SEARCH_CAT_MUSIC):
            if not (
                RESOLUTION_REGEX.search(normalized) or CODEC_REGEX.search(normalized)
            ):
                continue
        if XXX_REGEX.search(normalized) and "xxx" not in match_search_string.lower():
            continue
        if is_valid_release(
            normalized, search_category, match_search_string, season, episode
        ):
            chosen_title = normalized
            break

    if not chosen_title:
        return None

    date_elem = target_post.select_one("time.u-dt")
    iso_date = date_elem.get("datetime", "") if date_elem else ""
    published = _convert_to_rss_date(iso_date, fallback=False)
    if published is None:
        published = fallback_date(
            source_key,
            pinned_url + "\0" + chosen_title,
            candidate=_convert_to_rss_date(None),
        )

    mb = _extract_size_mb_from_post(target_post)
    link = generate_download_link(
        shared_state,
        chosen_title,
        pinned_url,
        mb,
        "",
        imdb_id or "",
        source_key,
    )
    return {
        "details": {
            "title": chosen_title,
            "hostname": source_key,
            "imdb_id": imdb_id,
            "link": link,
            "size": mb * 1024 * 1024,
            "date": published,
            "source": pinned_url,
        },
        "type": "protected",
    }


def _candidate_titles_from_reply_post(post, thread_title, base_search_category):
    content = _own_message_content(post)
    candidates = []

    for selector in ("h1", "h2", "h3", "h4", "strong", "b"):
        for elem in content.select(selector):
            cleaned = _clean_issue_title(elem.get_text(" ", strip=True))
            if 4 <= len(cleaned) <= 200 and cleaned not in candidates:
                candidates.append(cleaned)

    for line in content.get_text("\n", strip=True).splitlines()[:12]:
        cleaned = _clean_issue_title(line)
        if 4 <= len(cleaned) <= 200 and cleaned not in candidates:
            candidates.append(cleaned)

    if thread_title and not (
        base_search_category == SEARCH_CAT_BOOKS
        and _has_annual_thread_keyword(thread_title)
    ):
        candidates.append(thread_title)

    return candidates


def _extract_size_mb_from_post(post):
    content = _own_message_content(post)
    text = content.get_text("\n", strip=True)
    match = re.search(
        r"(?i)(?:\b(?:size|gr\u00f6\u00dfe|gr\u00f6sse|groesse|grosse)\s*[:=]\s*|\|\s*)"
        r"(\d+(?:[.,]\d+)?)\s*([kmgt]i?b)\b",
        text,
    )
    if not match:
        return 0

    size = float(match.group(1).replace(",", "."))
    unit = match.group(2).lower()
    if unit.startswith("k"):
        return round(size / 1024)
    if unit.startswith("m"):
        return round(size)
    if unit.startswith("g"):
        return round(size * 1024)
    if unit.startswith("t"):
        return round(size * 1024 * 1024)
    return 0


def _post_contains_supported_download(post):
    content = _own_message_content(post)
    for url in re.findall(r"https?://[^\s<>'\"]+", str(content), re.IGNORECASE):
        parsed = _safe_urlsplit(url)
        host = (parsed.netloc or "").lower()
        path = parsed.path or ""

        if re.search(r"(?:filecrypt|hide|keeplinks|tolink)\.", host, re.IGNORECASE):
            return True

        if not path or path == "/" or _AFFILIATE_PATH_RE.match(path):
            continue
        if path.lower().startswith(("/folder/", "/openlinks")):
            continue

        direct_hoster = _normalize_direct_hoster_name(host)
        if direct_hoster in SHARE_HOSTERS_LOWERCASE:
            return True

    return False


def _normalize_direct_hoster_name(host):
    normalized = str(host or "").lower().strip()
    if "://" in normalized:
        parsed = _safe_urlsplit(normalized)
        normalized = parsed.netloc or parsed.path

    if normalized.startswith("www."):
        normalized = normalized[4:]

    normalized = normalized.split("/", 1)[0]
    normalized = normalized.split(":", 1)[0]
    normalized = normalized.split(".", 1)[0]

    if normalized == "rg":
        return "rapidgator"
    if normalized in {"ddl", "ddlto"}:
        return "ddownload"
    return normalized


def _extract_issue_title_from_post(post, search_string):
    content = _own_message_content(post)

    for selector in ("h1", "h2", "h3", "h4", "strong", "b"):
        for element in content.select(selector):
            candidate = _clean_issue_title(element.get_text(" ", strip=True))
            if _looks_like_issue_title(candidate, search_string):
                return candidate

    text = content.get_text("\n", strip=True)
    for line in text.splitlines():
        candidate = _clean_issue_title(line)
        if _looks_like_issue_title(candidate, search_string):
            return candidate

    return ""


def _own_message_content(post):
    content = post.select_one("div.bbWrapper") or post
    soup = BeautifulSoup(str(content), "html.parser")

    for button in soup.select("button.bbCodeSpoiler-button, .bbCodeSpoiler-button"):
        button.decompose()

    for element in soup.find_all("blockquote"):
        element.decompose()

    for element in list(soup.find_all(class_=True)):
        if element.attrs is None:
            continue
        classes = " ".join(
            str(class_name).lower() for class_name in (element.get("class") or [])
        )
        if "quote" in classes:
            element.decompose()

    return soup


def _clean_issue_title(title):
    title = unescape(str(title or ""))
    title = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", title)
    title = re.sub(r"https?://\S+", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" -:|")
    return title


def _looks_like_issue_title(title, search_string):
    if _has_disallowed_bundle_keyword(title, search_string):
        return False
    return _looks_like_issue_heading_structure(title, search_string)


def _has_issue_date_context(normalized_title):
    month_pattern = (
        r"january|february|march|april|may|june|july|august|september|october|"
        r"november|december|januar|februar|maerz|marz|april|mai|juni|juli|"
        r"august|september|oktober|november|dezember"
    )
    if re.search(
        rf"\b(?:\d{{1,2}}\s+)?(?:{month_pattern})\s+(?:19|20)\d{{2}}\b",
        normalized_title,
    ):
        return True
    if re.search(
        rf"\b\d{{1,2}}\.\s*(?:{month_pattern})\s+(?:19|20)\d{{2}}\b",
        normalized_title,
    ):
        return True
    if re.search(r"\b\d{1,3}\s*[-/]\s*(?:19|20)\d{2}\b", normalized_title):
        return True
    if re.search(r"\b\d{1,3}\s+(?:19|20)\d{2}\b", normalized_title):
        return True
    if re.search(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b", normalized_title):
        return True

    return False


def _complete_issue_title(issue_title, search_string, default_year):
    completed = issue_title
    base_query = re.sub(r"\b(?:19|20)\d{2}\b", " ", str(search_string or "")).strip()
    base_query = re.sub(r"\s+", " ", base_query)

    if base_query and not _magazine_title_matches(base_query, completed):
        completed = f"{base_query} {completed}"
    if not re.search(r"(?:19|20)\d{2}", completed):
        completed = f"{completed} {default_year}"

    return completed


def _post_url(page_url, post):
    fragment = _post_fragment(post)
    if not fragment:
        return page_url

    split_url = _safe_urlsplit(page_url)
    return urlunsplit(
        (
            split_url.scheme,
            split_url.netloc,
            split_url.path,
            split_url.query,
            fragment,
        )
    )


def _post_fragment(post):
    for attr in ("data-content", "id"):
        value = str(post.get(attr) or "").strip("#")
        if value:
            return re.sub(r"^js-", "", value)

    return ""
