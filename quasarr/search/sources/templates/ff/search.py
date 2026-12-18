# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import html
import re
import time
from datetime import datetime, timedelta
from email.utils import format_datetime
from urllib.parse import quote_plus, urljoin

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    FEED_REQUEST_TIMEOUT_SECONDS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MOVIES_HD,
    SEARCH_CAT_MOVIES_UHD,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.i18n import LogMessage, translate
from quasarr.providers import shared_state
from quasarr.providers.cloudflare import LazyBrowserSolverSession
from quasarr.providers.hostname_issues import (
    SiteUnreachableError,
    clear_hostname_issue,
    mark_hostname_issue,
)
from quasarr.providers.imdb_metadata import get_localized_title
from quasarr.providers.log import debug, info, trace, warn
from quasarr.providers.utils import (
    convert_to_mb,
    generate_download_link,
    get_recently_searched,
    is_imdb_id,
    is_valid_release,
    sanitize_string,
)
from quasarr.search.sources.helpers.search_release import SearchRelease
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.search.sources.templates import site_url
from quasarr.storage.publish_dates import fallback_date

_RATE_LIMITED = object()


class Source(AbstractSearchSource):
    initials = "ff"
    language = "de"
    supports_imdb = True
    supports_phrase = False
    supports_date_numbering = False
    supported_categories = [
        SEARCH_CAT_MOVIES,
        SEARCH_CAT_MOVIES_HD,
        SEARCH_CAT_MOVIES_UHD,
    ]

    def feed(
        self, shared_state: shared_state, start_time: float, search_category: str
    ) -> list[SearchRelease]:
        cf_session = LazyBrowserSolverSession(shared_state)
        try:
            return self._feed(shared_state, start_time, search_category, cf_session)
        finally:
            cf_session.close()

    def _feed(self, shared_state, start_time, search_category, cf_session):
        releases = []
        host = shared_state.values["config"]("Hostnames").get(self.initials)
        password = host
        headers = {"User-Agent": shared_state.values["user_agent"]}

        date = datetime.now()
        days_to_cover = 2

        while days_to_cover > 0:
            days_to_cover -= 1
            if _feed_timed_out(start_time):
                debug(
                    translate(
                        "FF feed stopped before next date because timeout budget expired"
                    )
                )
                break

            formatted_date = date.strftime("%Y-%m-%d")
            date -= timedelta(days=1)
            timeout = _remaining_feed_timeout(start_time)
            if timeout is None:
                break

            try:
                r = cf_session.get(
                    site_url(
                        shared_state, self.initials, "updates", date=formatted_date
                    ),
                    headers,
                    timeout,
                    request_get=requests.get,
                )
                if _report_rate_limit(r, self.initials, "feed"):
                    return releases
                r.raise_for_status()
            except Exception as e:
                warn(
                    translate(
                        "Error loading feed: {e} for {formatted_date}",
                        e=e,
                        formatted_date=formatted_date,
                    )
                )
                mark_hostname_issue(self.initials, "feed", e)
                return releases

            content = BeautifulSoup(r.text, "html.parser")
            items = content.select("div.sra")

            for item in items:
                if _feed_timed_out(start_time):
                    debug(translate("FF feed stopped while reading releases"))
                    break

                try:
                    if not item.find("a", href=True, recursive=False):
                        continue
                    published = _parse_feed_date(formatted_date, item)

                    release_titles = {
                        a.get_text(strip=True): urljoin(f"https://{host}", a["href"])
                        for a in item.select("h2 > span > a[href]")
                        if a.get_text(strip=True)
                    }
                    for title, source in release_titles.items():
                        link = generate_download_link(
                            shared_state,
                            title,
                            source,
                            0,
                            password,
                            None,
                            self.initials,
                        )
                        releases.append(
                            {
                                "details": {
                                    "title": title,
                                    "hostname": self.initials,
                                    "imdb_id": None,
                                    "link": link,
                                    "size": 0,
                                    "date": published,
                                    "source": source,
                                },
                                "type": "protected",
                            }
                        )
                except Exception as e:
                    warn(translate("Error parsing feed: {e}", e=e))
                    mark_hostname_issue(
                        self.initials,
                        "feed",
                        e,
                    )

        debug(translate("Time taken: {elapsed:.2f}s", elapsed=time.time() - start_time))

        if releases:
            clear_hostname_issue(self.initials)
        return releases

    def search(
        self,
        shared_state: shared_state,
        start_time: float,
        search_category: str,
        search_string: str = "",
        season: int = None,
        episode: int = None,
        episode_year: int = None,
        episode_month: int = None,
        episode_day: int = None,
    ) -> list[SearchRelease]:
        cf_session = LazyBrowserSolverSession(shared_state)
        try:
            return self._search(
                shared_state,
                start_time,
                search_category,
                search_string,
                season,
                episode,
                episode_year,
                episode_month,
                episode_day,
                cf_session,
            )
        finally:
            cf_session.close()

    def _search(
        self,
        shared_state,
        start_time,
        search_category,
        search_string,
        season,
        episode,
        episode_year,
        episode_month,
        episode_day,
        cf_session,
    ):
        releases = []
        host = shared_state.values["config"]("Hostnames").get(self.initials)
        password = host

        imdb_id_in_search = is_imdb_id(search_string)
        if imdb_id_in_search:
            search_string = get_localized_title(
                shared_state, imdb_id_in_search, "de", search_category
            )
            if not search_string:
                info(
                    translate(
                        "Could not extract title from IMDb-ID {imdb_id_in_search}",
                        imdb_id_in_search=imdb_id_in_search,
                    )
                )
                return releases
            search_string = html.unescape(search_string)

        headers = {"User-Agent": shared_state.values["user_agent"]}
        url = site_url(
            shared_state, self.initials, "api_search", query=quote_plus(search_string)
        )

        try:
            r = cf_session.get(
                url,
                headers,
                SEARCH_REQUEST_TIMEOUT_SECONDS,
                request_get=requests.get,
            )
            if _report_rate_limit(r, self.initials, "search"):
                return releases
            r.raise_for_status()
            feed = r.json()
        except Exception as e:
            warn(translate("Error loading search: {e}", e=e))
            mark_hostname_issue(
                self.initials,
                "search",
                e,
            )
            return releases

        for result in feed.get("result", []):
            sanitized_search_string = sanitize_string(search_string)
            sanitized_title = sanitize_string(result.get("title", ""))
            if not re.search(
                rf"\b{re.escape(sanitized_search_string)}\b", sanitized_title
            ):
                trace(
                    translate(
                        "Search string '{search_string}' doesn't match '{title}'",
                        search_string=search_string,
                        title=result.get("title"),
                    )
                )
                continue

            movie_id = result.get("url_id")
            if not movie_id:
                continue

            movie_data = _load_movie_data(
                self,
                shared_state,
                movie_id,
                headers,
                cf_session,
            )
            if movie_data is _RATE_LIMITED:
                return releases
            if not movie_data:
                continue

            imdb_id = movie_data.get("imdb_id")
            if imdb_id_in_search and imdb_id and imdb_id != imdb_id_in_search:
                trace(
                    translate(
                        "Skipping result '{title}' due to IMDb ID mismatch.",
                        title=result.get("title"),
                    )
                )
                continue
            if imdb_id is None:
                imdb_id = imdb_id_in_search

            for entry in movie_data["entries"]:
                title = entry.get("title")
                if not title:
                    continue
                if not is_valid_release(title, search_category, search_string):
                    continue

                source = f"https://{host}/{movie_id}/{title}"
                mb = entry.get("mb", 0)
                link = generate_download_link(
                    shared_state,
                    title,
                    source,
                    mb,
                    password,
                    imdb_id,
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
                            "date": fallback_date(
                                self.initials,
                                source,
                                timedelta(hours=1),
                                candidate=(
                                    datetime.now() - timedelta(hours=1)
                                ).strftime("%Y-%m-%d %H:%M:%S"),
                            ),
                            "source": f"https://{host}/{movie_id}",
                        },
                        "type": "protected",
                    }
                )

        debug(translate("Time taken: {elapsed:.2f}s", elapsed=time.time() - start_time))

        if releases:
            clear_hostname_issue(self.initials)
        return releases


def _load_movie_data(source, shared_state, movie_id, headers, cf_session):
    context = "recents_ff"
    threshold = 60
    recently_searched = get_recently_searched(shared_state, context, threshold)
    entry = recently_searched.get(movie_id, {})
    ts = entry.get("timestamp")
    use_cache = ts and ts > datetime.now() - timedelta(seconds=threshold)
    if use_cache and entry.get("entries"):
        debug(translate("Using cached content for '/{movie_id}'", movie_id=movie_id))
        return entry

    movie_url = site_url(shared_state, Source.initials, "movie", movie_id=movie_id)
    try:
        r = cf_session.get(
            movie_url,
            headers,
            SEARCH_REQUEST_TIMEOUT_SECONDS,
            request_get=requests.get,
        )
        if _report_rate_limit(r, source.initials, "search"):
            return _RATE_LIMITED
        r.raise_for_status()
        movie_page = r.text
    except Exception as e:
        debug(
            translate(
                "Failed to load movie page for {movie_id}: {e}", movie_id=movie_id, e=e
            )
        )
        mark_hostname_issue(source.initials, "search", e)
        return None

    content = BeautifulSoup(movie_page, "html.parser")
    imdb_link = content.find("a", href=re.compile(r"imdb\.com/title/tt\d+"))
    imdb_id = re.search(r"tt\d+", str(imdb_link)).group() if imdb_link else None
    token_match = re.search(r"initMovie\('([^']+)'", movie_page)
    if not token_match:
        mark_hostname_issue(
            source.initials, "search", LogMessage("Missing movie token")
        )
        return None

    try:
        r = cf_session.get(
            site_url(
                shared_state,
                Source.initials,
                "api_releases",
                token=token_match.group(1),
            ),
            headers,
            SEARCH_REQUEST_TIMEOUT_SECONDS,
            request_get=requests.get,
        )
        if _report_rate_limit(r, source.initials, "search"):
            return _RATE_LIMITED
        r.raise_for_status()
        data_html = r.json().get("html", "")
    except Exception as e:
        debug(
            translate(
                "Failed to load movie API for {movie_id}: {e}", movie_id=movie_id, e=e
            )
        )
        mark_hostname_issue(source.initials, "search", e)
        return None

    movie_data = {
        "timestamp": datetime.now(),
        "imdb_id": imdb_id,
        "entries": _parse_entries(data_html),
    }
    recently_searched[movie_id] = movie_data
    shared_state.update(context, recently_searched)
    return movie_data


def _report_rate_limit(response, initials, operation):
    if response.status_code != 429:
        # The rate-limit JSON can arrive with HTTP 200, including via the browser.
        if '"limit reached"' not in response.text:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        if not isinstance(payload, dict) or payload.get("error") != "limit reached":
            return False
    mark_hostname_issue(
        initials, operation, SiteUnreachableError("Request limit reached")
    )
    return True


def _parse_entries(data_html):
    content = BeautifulSoup(data_html, "html.parser")
    entries = []
    for item in content.select("div.entry"):
        try:
            title = item.select_one("span.morespec").get_text(strip=True)
            size_text = _extract_labeled_text(item, "Größe:")
            mb = convert_to_mb(_extract_size(size_text)) if size_text else 0
            entries.append({"title": title, "mb": mb})
        except Exception as e:
            debug(translate("Error parsing FF release entry: {e}", e=e))
    return entries


def _extract_labeled_text(entry, label):
    for item in entry.select("span.audiotag"):
        text = item.get_text(" ", strip=True)
        if text.startswith(label):
            return text.removeprefix(label).strip()
    return ""


def _extract_size(text):
    match = re.match(r"(\d+(\.\d+)?) ([A-Za-z]+)", text)
    if not match:
        raise ValueError(f"Invalid size format: {text}")
    return {"size": match.group(1), "sizeunit": match.group(3)}


def _parse_feed_date(formatted_date, item):
    published_time = item.select_one("span.timed").get_text(strip=True)
    parsed = datetime.strptime(f"{formatted_date} {published_time}", "%Y-%m-%d %H:%M")
    return format_datetime(parsed.astimezone())


def _feed_timed_out(start_time):
    return time.time() - start_time >= FEED_REQUEST_TIMEOUT_SECONDS


def _remaining_feed_timeout(start_time):
    if start_time is None:
        return FEED_REQUEST_TIMEOUT_SECONDS
    remaining = FEED_REQUEST_TIMEOUT_SECONDS - (time.time() - start_time)
    if remaining <= 0:
        return None
    return max(0.1, remaining)
