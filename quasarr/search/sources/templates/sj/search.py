# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import re
import time
from datetime import datetime, timedelta

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    FEED_REQUEST_TIMEOUT_SECONDS,
    SEARCH_CAT_SHOWS,
    SEARCH_CAT_SHOWS_ANIME,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.hostname_issues import clear_hostname_issue, mark_hostname_issue
from quasarr.providers.imdb_metadata import get_localized_title
from quasarr.providers.log import debug, info, trace
from quasarr.providers.utils import (
    date_numbering_title_search_strings,
    generate_download_link,
    is_imdb_id,
    is_valid_release,
    sanitize_string,
)
from quasarr.search.sources.helpers.search_release import SearchRelease
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.search.sources.templates import site_url
from quasarr.storage.publish_dates import fallback_date


class Source(AbstractSearchSource):
    initials = "sj"
    language = "de"
    requires_account = True
    supports_imdb = True
    supports_phrase = False
    supports_date_numbering = True
    supported_categories = [SEARCH_CAT_SHOWS, SEARCH_CAT_SHOWS_ANIME]
    requires_login = True

    def feed(
        self, shared_state: shared_state, start_time: float, search_category: str
    ) -> list[SearchRelease]:
        releases = []

        sj_host = shared_state.values["config"]("Hostnames").get(self.initials)
        password = sj_host

        headers = {"User-Agent": shared_state.values["user_agent"]}

        for days in range(4):
            url = site_url(shared_state, self.initials, "api_latest", days=days)

            try:
                r = requests.get(
                    url, headers=headers, timeout=FEED_REQUEST_TIMEOUT_SECONDS
                )
                r.raise_for_status()
                data = json.loads(r.content)
            except Exception as e:
                info(translate("feed load error: {e}", e=e))
                mark_hostname_issue(self.initials, "feed", e)
                return releases

            for release in data:
                try:
                    title = release.get("name").rstrip(".")
                    if not title:
                        continue

                    published = _convert_to_rss_date(release.get("createdAt"))
                    if not published:
                        continue

                    media = release.get("_media", {})
                    slug = media.get("slug")
                    if not slug:
                        continue

                    series_url = site_url(
                        shared_state, self.initials, "series", slug=slug
                    )

                    mb = 0
                    size = 0
                    imdb_id = None

                    link = generate_download_link(
                        shared_state,
                        title,
                        series_url,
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
                                "size": size,
                                "date": published,
                                "source": series_url,
                            },
                            "type": "protected",
                        }
                    )

                except Exception as e:
                    debug(translate("feed parse error: {e}", e=e))
                    continue

            if releases:
                break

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
        releases = []

        sj_host = shared_state.values["config"]("Hostnames").get(self.initials)
        password = sj_host

        imdb_id = is_imdb_id(search_string)
        if not imdb_id:
            return releases

        localized_title = get_localized_title(
            shared_state, imdb_id, "de", search_category
        )
        if not localized_title:
            info(translate("no localized title for IMDb {imdb_id}", imdb_id=imdb_id))
            return releases
        match_search_string = localized_title if episode_date else search_string
        query_strings = (
            date_numbering_title_search_strings(localized_title)
            if episode_date
            else [localized_title]
        )

        headers = {"User-Agent": shared_state.values["user_agent"]}
        search_url = site_url(shared_state, self.initials, "series_search")
        results = []
        for query_string in query_strings:
            try:
                r = requests.get(
                    search_url,
                    headers=headers,
                    params={"q": query_string},
                    timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                )
                r.raise_for_status()
                soup = BeautifulSoup(r.content, "html.parser")
                results.extend(
                    (result, query_string)
                    for result in soup.find_all("a", href=re.compile(r"^/serie/"))
                )
            except Exception as e:
                info(translate("search load error: {e}", e=e))
                mark_hostname_issue(
                    self.initials,
                    "search",
                    e,
                )

        seen_series_urls = set()

        for result, query_string in results:
            try:
                result_title = result.get_text(strip=True)

                sanitized_title = sanitize_string(result_title)
                sanitized_search_string = sanitize_string(query_string)

                if not re.search(
                    rf"\b{re.escape(sanitized_search_string)}\b", sanitized_title
                ):
                    trace(
                        translate(
                            "Search string '{localized_title}' doesn't match '{result_title}'",
                            localized_title=localized_title,
                            result_title=result_title,
                        )
                    )
                    continue

                trace(
                    translate(
                        "Matched search string '{localized_title}' with result '{result_title}'",
                        localized_title=localized_title,
                        result_title=result_title,
                    )
                )

                series_url = f"https://{sj_host}{result['href']}"
                if series_url in seen_series_urls:
                    continue
                seen_series_urls.add(series_url)

                r = requests.get(
                    series_url,
                    headers=headers,
                    timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                )
                r.raise_for_status()
                media_id_match = re.search(r'data-mediaid="([^"]+)"', r.text)
                if not media_id_match:
                    debug(
                        translate(
                            "no media id for {result_title}", result_title=result_title
                        )
                    )
                    continue

                media_id = media_id_match.group(1)
                api_url = site_url(
                    shared_state, self.initials, "api_media_releases", media_id=media_id
                )

                r = requests.get(
                    api_url,
                    headers=headers,
                    timeout=SEARCH_REQUEST_TIMEOUT_SECONDS,
                )
                r.raise_for_status()
                data = json.loads(r.content)

                for season_block in data.values():
                    for item in season_block.get("items", []):
                        title = item.get("name").rstrip(".")
                        if not title:
                            continue

                        if not is_valid_release(
                            title,
                            search_category,
                            match_search_string,
                            season,
                            episode,
                            episode_date,
                        ):
                            continue

                        published = _convert_to_rss_date(item.get("createdAt"))
                        if not published:
                            debug(
                                translate("no published date for {title}", title=title)
                            )
                            published = fallback_date(
                                self.initials,
                                series_url + "\0" + title,
                                timedelta(hours=1),
                                candidate=(
                                    datetime.now() - timedelta(hours=1)
                                ).strftime("%Y-%m-%d %H:%M:%S"),
                            )

                        mb = 0
                        size = 0

                        link = generate_download_link(
                            shared_state,
                            title,
                            series_url,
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
                                    "size": size,
                                    "date": published,
                                    "source": series_url,
                                },
                                "type": "protected",
                            }
                        )

            except Exception as e:
                debug(translate("search parse error: {e}", e=e))
                continue

        debug(translate("Time taken: {elapsed:.2f}s", elapsed=time.time() - start_time))

        if releases:
            clear_hostname_issue(self.initials)
        return releases


def _convert_to_rss_date(date_str):
    try:
        return datetime.fromisoformat(date_str.replace("Z", "+00:00")).strftime(
            "%a, %d %b %Y %H:%M:%S +0000"
        )
    except Exception:
        return ""
