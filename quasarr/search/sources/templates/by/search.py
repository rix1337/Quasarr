# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import html
import re
import time
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    CODEC_REGEX,
    FEED_REQUEST_TIMEOUT_SECONDS,
    RESOLUTION_REGEX,
    SEARCH_CAT_BOOKS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
    XXX_REGEX,
)
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.hostname_issues import clear_hostname_issue, mark_hostname_issue
from quasarr.providers.imdb_metadata import get_localized_title, get_year
from quasarr.providers.log import debug, info, warn
from quasarr.providers.utils import (
    convert_to_mb,
    date_numbering_title_search_strings,
    generate_download_link,
    get_base_search_category_id,
    is_imdb_id,
    is_valid_release,
    normalize_magazine_title,
)
from quasarr.search.sources.helpers.custom_source import SITE_ZONES, parse_date
from quasarr.search.sources.helpers.search_release import SearchRelease
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.search.sources.templates import site_url


class Source(AbstractSearchSource):
    initials = "by"
    language = "de"
    supports_imdb = True
    supports_phrase = True
    supports_date_numbering = True
    supported_categories = [
        SEARCH_CAT_BOOKS,
        SEARCH_CAT_MOVIES,
        SEARCH_CAT_SHOWS,
        SEARCH_CAT_MUSIC,
    ]

    def feed(
        self, shared_state: shared_state, start_time: float, search_category: str
    ) -> list[SearchRelease]:
        by = shared_state.values["config"]("Hostnames").get(self.initials)
        password = by

        base_search_category = get_base_search_category_id(search_category)

        if base_search_category == SEARCH_CAT_BOOKS:
            feed_type = "feed_books"
        elif base_search_category == SEARCH_CAT_MOVIES:
            feed_type = "feed_movies"
        elif base_search_category == SEARCH_CAT_SHOWS:
            feed_type = "feed_shows"
        elif base_search_category == SEARCH_CAT_MUSIC:
            feed_type = "feed_music"
        else:
            warn(
                translate(
                    "Invalid search category: {search_category}",
                    search_category=search_category,
                )
            )
            return []

        base_url = f"https://{by}"
        url = site_url(shared_state, self.initials, feed_type)
        headers = {"User-Agent": shared_state.values["user_agent"]}
        try:
            r = requests.get(url, headers=headers, timeout=FEED_REQUEST_TIMEOUT_SECONDS)
            r.raise_for_status()
            soup = BeautifulSoup(r.content, "html.parser")
            releases = self._parse_posts(
                soup,
                shared_state,
                base_url,
                password,
                search_category=search_category,
            )
        except Exception as e:
            warn(translate("Error loading feed: {e}", e=e))
            mark_hostname_issue(self.initials, "feed", e)
            releases = []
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
        episode_date=None,
    ) -> list[SearchRelease]:
        by = shared_state.values["config"]("Hostnames").get(self.initials)
        password = by

        imdb_id = is_imdb_id(search_string)
        if imdb_id:
            title = get_localized_title(shared_state, imdb_id, "de", search_category)
            if not title:
                info(
                    translate(
                        "Could not extract title from IMDb-ID {imdb_id}",
                        imdb_id=imdb_id,
                    )
                )
                return []
            search_string = html.unescape(title)
            if not season and episode_date is None:
                if year := get_year(imdb_id):
                    search_string += f" {year}"

        base_url = f"https://{by}"
        headers = {"User-Agent": shared_state.values["user_agent"]}
        match_search_string = search_string
        search_strings = (
            [date_numbering_title_search_strings(search_string)[0]]
            if episode_date
            else [search_string]
        )
        try:
            releases = []
            seen_links = set()
            for query in search_strings:
                pending = [
                    site_url(
                        shared_state, self.initials, "search", query=quote_plus(query)
                    )
                ]
                visited = set()
                while pending and len(visited) < 30:
                    url = pending.pop(0)
                    if url in visited:
                        continue
                    visited.add(url)
                    r = requests.get(
                        url,
                        headers=headers,
                        timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                    )
                    r.raise_for_status()
                    soup = BeautifulSoup(r.content, "html.parser")
                    page_releases = self._parse_posts(
                        soup,
                        shared_state,
                        base_url,
                        password,
                        is_search=True,
                        search_category=search_category,
                        search_string=match_search_string,
                        season=season,
                        episode=episode,
                        episode_date=episode_date,
                    )
                    if episode_date is None:
                        releases.extend(page_releases)
                    else:
                        for release in page_releases:
                            source = release["details"]["source"]
                            if source not in seen_links:
                                seen_links.add(source)
                                releases.append(release)
                    if episode_date is None:
                        continue
                    for anchor in soup.find_all("a", href=True):
                        page_url = urljoin(base_url, html.unescape(anchor["href"]))
                        parsed = urlparse(page_url)
                        if parsed.netloc != by:
                            continue
                        if parse_qs(parsed.query).get("q") != [query]:
                            continue
                        if page_url not in visited and page_url not in pending:
                            pending.append(page_url)
        except Exception as e:
            warn(translate("Error loading search: {e}", e=e))
            mark_hostname_issue(self.initials, "search", e)
            releases = []
        debug(translate("Time taken: {elapsed:.2f}s", elapsed=time.time() - start_time))

        if releases:
            clear_hostname_issue(self.initials)
        return releases

    def _parse_posts(
        self,
        soup,
        shared_state,
        base_url,
        password,
        is_search=False,
        search_category=None,
        search_string=None,
        season=None,
        episode=None,
        episode_date=None,
    ):
        releases = []

        base_search_category = get_base_search_category_id(search_category)

        if not is_search:
            feed_container = soup.find(
                "table", class_="AUDIO_ITEMLIST"
            )  # it is actually called this way
            candidates = []
            if feed_container:
                for tbl in feed_container.find_all("table"):
                    if tbl.find(string=re.compile(r"Erstellt am:")):
                        candidates.append(tbl)

            # --- FALLBACK LOGIC ---
            # If the standard audio list logic found nothing, check the default list layout
            if not candidates:
                feed_container = soup.find("table", class_="DEFAULT_ITEMLIST")
                if feed_container:
                    # This layout uses TRs for items instead of nested Tables
                    # We filter by looking for the "TITLE" paragraph class unique to content rows
                    for tr in feed_container.find_all("tr"):
                        if tr.find("p", class_="TITLE"):
                            candidates.append(tr)

            items = candidates
        else:
            search_table = soup.find("table", class_="SEARCH_ITEMLIST")
            items = []
            if search_table:
                items = [
                    tr
                    for tr in search_table.find_all("tr")
                    if tr.find("p", class_="TITLE")
                    and tr.find("p", class_="TITLE").find("a", href=True)
                ]

        for entry in items:
            if entry.find("table"):
                continue  # Skip header rows
            try:
                if not is_search:
                    table = entry
                    # title & source
                    try:
                        link_tag = table.find("th").find("a")
                    except AttributeError:
                        link_tag = table.find("a")
                    title = link_tag.get_text(strip=True)
                    if not title:
                        try:
                            title = link_tag.get("title", "")
                        except:
                            pass
                    if not title:
                        continue
                    if base_search_category == SEARCH_CAT_BOOKS:
                        # magazarr can only detect specific date formats / issue numbering for magazines
                        title = normalize_magazine_title(title)
                    else:
                        title = title.replace(" ", ".")

                    source = base_url + link_tag["href"]
                    # extract date and size
                    date_str = size_str = None
                    for row in table.find_all("tr", height=True):
                        cols = row.find_all("td")
                        if len(cols) == 2:
                            label = cols[0].get_text(strip=True)
                            val = cols[1].get_text(strip=True)
                            if label.startswith("Erstellt am"):
                                date_str = val
                            elif label.startswith("Größe"):
                                size_str = val

                    if not date_str:
                        cols = entry.find_all("td")
                        if len(cols) >= 2:
                            val = cols[1].get_text(strip=True)
                            if re.match(r"\d{2}\.\d{2}\.\d{2} \d{2}:\d{2}", val):
                                date_str = val

                    if not size_str:
                        cols = entry.find_all("td")
                        for col in cols:
                            val = col.get_text(strip=True)
                            # a title may also start with a number
                            if re.fullmatch(
                                r"\d+(?:[.,]\d+)?\s*[KMGT]?B", val, re.IGNORECASE
                            ):
                                size_str = val
                                break

                    published = _convert_to_rss_date(date_str) if date_str else ""
                    if not published:
                        debug(translate("Missing publication date"))
                    size_info = (
                        _extract_size(size_str)
                        if size_str
                        else {"size": "0", "sizeunit": "MB"}
                    )
                    # the number alone ignored the unit: "4,59 GB" became 4.59 MB
                    try:
                        mb = convert_to_mb(size_info)
                    except ValueError:
                        mb = float(size_info["size"])
                    size_bytes = int(mb * 1024 * 1024)
                    imdb_id = None
                else:
                    row = entry
                    title_tag = row.find("p", class_="TITLE").find("a")
                    title = title_tag.get_text(strip=True)
                    if base_search_category == SEARCH_CAT_BOOKS:
                        # magazarr can only detect specific date formats / issue numbering for magazines
                        title = normalize_magazine_title(title)
                    else:
                        title = title.replace(" ", ".")
                        if not (
                            RESOLUTION_REGEX.search(title) or CODEC_REGEX.search(title)
                        ):
                            continue

                    if not is_valid_release(
                        title,
                        search_category,
                        search_string,
                        season,
                        episode,
                        episode_date,
                    ):
                        continue
                    if XXX_REGEX.search(title) and "xxx" not in search_string.lower():
                        continue

                    source = base_url + title_tag["href"]
                    date_cell = row.find_all("td")[2]
                    date_str = date_cell.get_text(strip=True)
                    if not re.match(r"\d{2}\.\d{2}\.\d{2} \d{2}:\d{2}", date_str):
                        cols = row.find_all("td")
                        if len(cols) >= 2:
                            val = cols[1].get_text(strip=True)
                            if re.match(r"\d{2}\.\d{2}\.\d{2} \d{2}:\d{2}", val):
                                date_str = val
                    published = _convert_to_rss_date(date_str)
                    size_bytes = 0
                    mb = 0
                    imdb_id = None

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
                            "size": size_bytes,
                            "date": published,
                            "source": source,
                        },
                        "type": "protected",
                    }
                )
            except Exception as e:
                debug(translate("Error parsing: {e}", e=e))
                continue

        return releases


def _convert_to_rss_date(date_str):
    """
    BY date format: 'dd.mm.yy HH:MM', e.g. '20.07.25 17:48', in German time
    """
    return parse_date(date_str, "%d.%m.%y %H:%M", zone=SITE_ZONES["de"]) or ""


def _extract_size(text):
    m = re.match(r"(\d+(?:[.,]\d+)?)\s*([A-Za-z]+)", text)
    if not m:
        raise ValueError(f"Invalid size format: {text!r}")
    size_str = m.group(1).replace(",", ".")
    sizeunit = m.group(2)
    size_float = float(size_str)  # convert to float here
    return {"size": size_float, "sizeunit": sizeunit}
