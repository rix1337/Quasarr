# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from threading import Lock

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    FEED_REQUEST_TIMEOUT_SECONDS,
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
    convert_to_mb,
    generate_download_link,
    get_base_search_category_id,
    is_imdb_id,
    is_valid_release,
)
from quasarr.search.sources.helpers.search_release import SearchRelease
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.search.sources.templates import site_url

# Every feed poll lists mostly the same posts, whose date and IMDb ID stay put.
_POST_FACTS_TTL_SECONDS = 24 * 60 * 60
_POST_FACTS_MAX_ENTRIES = 1000
_post_facts = {}
_post_facts_lock = Lock()


class Source(AbstractSearchSource):
    initials = "he"
    language = "en"
    supports_imdb = True
    supports_phrase = False
    supports_date_numbering = True
    supported_categories = [SEARCH_CAT_MOVIES, SEARCH_CAT_SHOWS, SEARCH_CAT_SHOWS_ANIME]

    def feed(
        self, shared_state: shared_state, start_time: float, search_category: str
    ) -> list[SearchRelease]:
        return self.search(shared_state, start_time, search_category)

    def search(
        self,
        shared_state: shared_state,
        start_time: float,
        search_category: str,
        search_string: str = "",
        season: int = None,
        episode: int = None,
        episode_date=None,
    ) -> list[SearchRelease]:
        releases = []
        base_search_category = get_base_search_category_id(search_category)

        if base_search_category == SEARCH_CAT_MOVIES:
            listing = "listing_movies"
        elif base_search_category == SEARCH_CAT_SHOWS:
            listing = "listing_shows"
        else:
            warn(
                translate(
                    "Unknown search category: {search_category}",
                    search_category=search_category,
                )
            )
            return releases

        source_search = ""
        match_search_string = search_string
        if search_string != "":
            imdb_id = is_imdb_id(search_string)
            if imdb_id:
                local_title = get_localized_title(
                    shared_state, imdb_id, "en", search_category
                )
                if not local_title:
                    info(translate("No title for IMDb {imdb_id}", imdb_id=imdb_id))
                    return releases
                if not season and episode_date is None:
                    year = get_year(imdb_id)
                    if year:
                        local_title += f" {year}"
                source_search = local_title
            else:
                return releases
            source_search = unescape(source_search)
            if episode_date is not None:
                match_search_string = source_search
        else:
            imdb_id = None

        if not source_search:
            search_type = "feed"
            timeout = FEED_REQUEST_TIMEOUT_SECONDS
        else:
            search_type = "search"
            timeout = SEARCH_REQUEST_TIMEOUT_SECONDS

        if episode_date is not None:
            source_search += f" {episode_date:%Y %m %d}"
        elif season:
            source_search += f" S{int(season):02d}"

            if episode:
                source_search += f"E{int(episode):02d}"

        url = site_url(shared_state, self.initials, listing)

        headers = {"User-Agent": shared_state.values["user_agent"]}
        params = {"s": source_search}

        try:
            r = requests.get(url, headers=headers, params=params, timeout=timeout)
            r.raise_for_status()
            soup = BeautifulSoup(r.content, "html.parser")
            results = soup.find_all("div", class_="item")
        except Exception as e:
            info(
                translate("{search_type} load error: {e}", search_type=search_type, e=e)
            )
            mark_hostname_issue(self.initials, search_type, e)
            return releases

        if not results:
            return releases

        for result in results:
            try:
                data = result.find("div", class_="data")
                if not data:
                    continue

                headline = data.find("h5")
                if not headline:
                    continue

                a = headline.find("a", href=True)
                if not a:
                    continue

                source = a["href"].strip()

                head_title = a.get_text(strip=True)
                if not head_title:
                    continue

                head_split = head_title.split(" – ")
                title = head_split[0].strip()

                if not is_valid_release(
                    title,
                    search_category,
                    match_search_string,
                    season,
                    episode,
                    episode_date,
                ):
                    trace(translate("invalid release {}"), title)
                    continue

                size_item = _extract_size(head_split[1].strip())
                mb = convert_to_mb(size_item)

                size = mb * 1024 * 1024

                published = ""
                post_time = data.find("span", class_="post-time")
                if post_time:
                    txt = post_time.get_text(" ", strip=True)
                    published = _parse_posted_ago(txt)
                    if published == "":
                        debug(translate("missing publish date for {}"), title)

                post_published, release_imdb_id = "", None
                try:
                    post_published, release_imdb_id = _get_post_facts(source, headers)
                except Exception as e:
                    mark_hostname_issue(
                        self.initials,
                        search_type,
                        e,
                    )
                # the relative "Posted N days ago" drifts with every search
                published = post_published or published
                if release_imdb_id is None:
                    trace(
                        translate("imdb link not found for title {title}", title=title)
                    )
                elif imdb_id and release_imdb_id != imdb_id:
                    trace(
                        translate(
                            "IMDb ID mismatch: expected {imdb_id}, found {release_imdb_id}",
                            imdb_id=imdb_id,
                            release_imdb_id=release_imdb_id,
                        )
                    )
                    continue

                if release_imdb_id is None:
                    release_imdb_id = imdb_id

                password = None

                link = generate_download_link(
                    shared_state,
                    title,
                    source,
                    mb,
                    password,
                    release_imdb_id,
                    self.initials,
                )

                releases.append(
                    {
                        "details": {
                            "title": title,
                            "hostname": self.initials,
                            "imdb_id": release_imdb_id,
                            "link": link,
                            "size": size,
                            "date": published,
                            "source": source,
                        },
                        "type": "protected",
                    }
                )
            except Exception as e:
                debug(translate("error parsing search result: {e}", e=e))
                continue

        elapsed = time.time() - start_time
        debug(translate("Time taken: {elapsed:.2f}s", elapsed=elapsed))
        if releases:
            clear_hostname_issue(self.initials)
        return releases


def _get_post_facts(url, headers):
    """Return the publish date and IMDb ID a post states, "" and None if absent."""
    now = time.monotonic()
    with _post_facts_lock:
        facts, expires = _post_facts.get(url, (None, 0))
    if facts and now < expires:
        return facts

    r = requests.get(url, headers=headers, timeout=SEARCH_REQUEST_TIMEOUT_SECONDS)
    soup = BeautifulSoup(r.content, "html.parser")
    facts = (_parse_published_meta(soup), _parse_imdb_id(soup))

    # an error page or a post still missing a fact is read again next time
    if r.ok and all(facts):
        with _post_facts_lock:
            _post_facts.pop(url, None)
            _post_facts[url] = (facts, now + _POST_FACTS_TTL_SECONDS)
            while len(_post_facts) > _POST_FACTS_MAX_ENTRIES:
                del _post_facts[next(iter(_post_facts))]
    return facts


def _parse_imdb_id(soup):
    imdb_link = soup.find("a", href=re.compile(r"imdb\.com/title/tt\d+", re.IGNORECASE))
    imdb_id = re.search(r"tt\d+", imdb_link["href"]) if imdb_link else None
    return imdb_id.group() if imdb_id else None


def _parse_published_meta(soup):
    meta = soup.find("meta", attrs={"itemprop": "datePublished"})
    try:
        published = datetime.fromisoformat(meta["content"])
        return published.astimezone(timezone.utc).strftime(
            "%a, %d %b %Y %H:%M:%S +0000"
        )
    except Exception:
        return ""


def _parse_posted_ago(txt):
    try:
        m = re.search(
            r"(\d+)\s*(sec|min|hour|day|week|month|year)s?", txt, re.IGNORECASE
        )
        if not m:
            return ""
        value = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("sec"):
            delta = timedelta(seconds=value)
        elif unit.startswith("min"):
            delta = timedelta(minutes=value)
        elif unit.startswith("hour"):
            delta = timedelta(hours=value)
        elif unit.startswith("day"):
            delta = timedelta(days=value)
        elif unit.startswith("week"):
            delta = timedelta(weeks=value)
        elif unit.startswith("month"):
            delta = timedelta(days=30 * value)
        else:
            delta = timedelta(days=365 * value)
        return (datetime.now(timezone.utc) - delta).strftime(
            "%a, %d %b %Y %H:%M:%S +0000"
        )
    except Exception:
        return ""


def _extract_size(text: str) -> dict:
    match = re.search(
        r"(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*([A-Za-z]+)", text
    )
    if match:
        size = match.group(1).replace(",", "")
        unit = match.group(2)
        return {"size": size, "sizeunit": unit}
    return {"size": "0", "sizeunit": "MB"}
