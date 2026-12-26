# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import html
import re
import time
from datetime import datetime, timedelta
from email.utils import format_datetime

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    FEED_REQUEST_TIMEOUT_SECONDS,
    SEARCH_CAT_SHOWS,
    SEARCH_CAT_SHOWS_ANIME,
    SEARCH_FANOUT_DEADLINE_SECONDS,
    SEARCH_REQUEST_TIMEOUT_SECONDS,
)
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.cloudflare import LazyBrowserSolverSession
from quasarr.providers.hostname_issues import clear_hostname_issue, mark_hostname_issue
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


class Source(AbstractSearchSource):
    initials = "sf"
    language = "de"
    supports_imdb = True
    supports_phrase = False
    supports_date_numbering = False
    supported_categories = [SEARCH_CAT_SHOWS, SEARCH_CAT_SHOWS_ANIME]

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
        sf = shared_state.values["config"]("Hostnames").get(self.initials)
        password = check(sf)

        headers = {
            "User-Agent": shared_state.values["user_agent"],
        }

        date = datetime.now()
        days_to_cover = 2

        while days_to_cover > 0:
            days_to_cover -= 1
            formatted_date = date.strftime("%Y-%m-%d")
            date -= timedelta(days=1)

            try:
                r = cf_session.get(
                    site_url(
                        shared_state, self.initials, "updates", date=formatted_date
                    ),
                    headers,
                    FEED_REQUEST_TIMEOUT_SECONDS,
                    request_get=requests.get,
                )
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
            items = content.find_all("div", {"class": "row"}, style=re.compile("order"))

            for item in items:
                try:
                    a = item.find("a", href=re.compile("/"))
                    title = a.text

                    if title:
                        try:
                            source = f"https://{sf}{a['href']}"
                            mb = 0  # size info is missing here
                            imdb_id = None  # imdb info is missing here

                            link = generate_download_link(
                                shared_state,
                                title,
                                source,
                                mb,
                                password,
                                imdb_id,
                                self.initials,
                            )
                        except:
                            continue

                        try:
                            size = mb * 1024 * 1024
                        except:
                            continue

                        try:
                            published = _parse_feed_date(formatted_date, item)
                        except:
                            continue

                        releases.append(
                            {
                                "details": {
                                    "title": title,
                                    "hostname": self.initials,
                                    "imdb_id": imdb_id,
                                    "link": link,
                                    "size": size,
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

        elapsed_time = time.time() - start_time
        debug(translate("Time taken: {elapsed_time:.2f}s", elapsed_time=elapsed_time))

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
        cf_session,
    ):
        releases = []
        sf = shared_state.values["config"]("Hostnames").get(self.initials)
        password = check(sf)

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

        # search API
        url = site_url(shared_state, self.initials, "api_search", query=search_string)
        headers = {"User-Agent": shared_state.values["user_agent"]}

        try:
            r = cf_session.get(
                url,
                headers,
                SEARCH_REQUEST_TIMEOUT_SECONDS,
                request_get=requests.get,
            )
            r.raise_for_status()
            feed = r.json()
        except Exception as e:
            warn(translate("Error loading search: {e}", e=e))
            mark_hostname_issue(self.initials, "search", e)
            return releases

        results = feed.get("result", [])
        for result in results:
            remaining_timeout = _remaining_search_timeout(start_time)
            if remaining_timeout is None:
                trace(
                    f"Search budget of {SEARCH_FANOUT_DEADLINE_SECONDS}s spent, skipping remaining results"
                )
                break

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
            trace(
                translate(
                    "Matched search string '{search_string}' with result '{title}'",
                    search_string=search_string,
                    title=result.get("title"),
                )
            )

            series_id = result.get("url_id")
            context = "recents_sf"
            threshold = 60
            recently_searched = get_recently_searched(shared_state, context, threshold)
            entry = recently_searched.get(series_id, {})
            ts = entry.get("timestamp")
            use_cache = ts and ts > datetime.now() - timedelta(seconds=threshold)

            if use_cache and entry.get("content"):
                debug(
                    translate(
                        "Using cached content for '/{series_id}'", series_id=series_id
                    )
                )
                data_html = entry["content"]
                imdb_cached = entry.get("imdb_id")
                if imdb_cached:
                    imdb_id = imdb_cached
                content = BeautifulSoup(data_html, "html.parser")
            else:
                # fresh fetch: record timestamp
                entry = {"timestamp": datetime.now()}

                # load series page
                series_url = site_url(
                    shared_state, self.initials, "series", series_id=series_id
                )
                try:
                    r = cf_session.get(
                        series_url,
                        headers,
                        remaining_timeout,
                        request_get=requests.get,
                    )
                    r.raise_for_status()
                    series_page = r.text
                    imdb_link = BeautifulSoup(series_page, "html.parser").find(
                        "a", href=re.compile(r"imdb\.com")
                    )
                    imdb_id = (
                        re.search(r"tt\d+", str(imdb_link)).group()
                        if imdb_link
                        else None
                    )
                    season_id = re.findall(r"initSeason\('(.+?)\',", series_page)[0]
                except Exception as e:
                    debug(
                        translate(
                            "Failed to load or parse series page for {series_id}",
                            series_id=series_id,
                        )
                    )
                    mark_hostname_issue(self.initials, "search", e)
                    continue

                remaining_timeout = _remaining_search_timeout(start_time)
                if remaining_timeout is None:
                    trace(
                        f"Search budget of {SEARCH_FANOUT_DEADLINE_SECONDS}s spent, skipping remaining results"
                    )
                    break

                # fetch API HTML
                epoch = str(datetime.now().timestamp()).replace(".", "")[:-3]
                api_url = site_url(
                    shared_state,
                    self.initials,
                    "api_season",
                    season_id=season_id,
                    season="ALL",
                    epoch=epoch,
                )
                trace(translate("Requesting SF API URL: {api_url}", api_url=api_url))
                try:
                    r = cf_session.get(
                        api_url,
                        headers,
                        remaining_timeout,
                        request_get=requests.get,
                    )
                    r.raise_for_status()
                    resp_json = r.json()
                    if resp_json.get("error"):
                        warn(
                            translate(
                                "SF API error for series '{series_id}' at URL {api_url}: {message}",
                                series_id=series_id,
                                api_url=api_url,
                                message=resp_json.get("message"),
                            )
                        )
                        continue
                    data_html = resp_json.get("html", "")
                except Exception as e:
                    warn(
                        translate(
                            "Error loading SF API for {series_id} at {api_url}: {e}",
                            series_id=series_id,
                            api_url=api_url,
                            e=e,
                        )
                    )
                    mark_hostname_issue(
                        self.initials,
                        "search",
                        e,
                    )
                    continue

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

                # cache content and imdb_id
                entry["content"] = data_html
                entry["imdb_id"] = imdb_id
                recently_searched[series_id] = entry
                shared_state.update(context, recently_searched)
                content = BeautifulSoup(data_html, "html.parser")

            # parse episodes/releases
            for item in content.find_all("h3"):
                try:
                    details = item.parent.parent.parent
                    title = details.find("small").text.strip()

                    mirrors = self._parse_mirrors(f"https://{sf}", details)
                    source = next(iter(mirrors["season"].values()), None)
                    if not source:
                        debug(
                            translate("No source mirror found for {title}", title=title)
                        )
                        continue

                    try:
                        size_string = (
                            item.find("span", {"class": "morespec"})
                            .text.split("|")[1]
                            .strip()
                        )
                        size_item = _extract_size(size_string)
                        mb = convert_to_mb(size_item)
                    except Exception as e:
                        debug(
                            translate(
                                "Error extracting size for {title}: {e}",
                                title=title,
                                e=e,
                            )
                        )
                        mb = 0

                    if episode:
                        try:
                            if not re.search(r"S\d{1,3}E\d{1,3}", title):
                                episodes_in_release = len(mirrors["episodes"])

                                # SF can list announced episodes without mirrors.
                                episode_data = next(
                                    (
                                        e
                                        for e in mirrors["episodes"]
                                        if e["number"] == int(episode) and e["links"]
                                    ),
                                    None,
                                )

                                if episode_data:
                                    title = re.sub(
                                        r"(S\d{1,3})", rf"\1E{int(episode):02d}", title
                                    )
                                else:
                                    debug(
                                        translate(
                                            "Episode '{episode}' data not found in mirrors for '{title}'",
                                            episode=episode,
                                            title=title,
                                        )
                                    )

                                if episodes_in_release:
                                    try:
                                        mb = convert_to_mb(
                                            {
                                                "size": float(size_item["size"])
                                                // episodes_in_release,
                                                "sizeunit": size_item["sizeunit"],
                                            }
                                        )
                                    except Exception as e:
                                        debug(
                                            translate(
                                                "Error calculating size for {title}: {e}",
                                                title=title,
                                                e=e,
                                            )
                                        )
                                        mb = 0
                        except Exception as e:
                            # Never fail silently here: a swallowed error drops
                            # the whole release from the results.
                            debug(
                                translate(
                                    "Error selecting episode '{episode}' for '{title}': {e}",
                                    episode=episode,
                                    title=title,
                                    e=e,
                                )
                            )
                            continue

                    # check down here on purpose, because the title may be modified at episode stage
                    if not is_valid_release(
                        title, search_category, search_string, season, episode
                    ):
                        continue

                    # The release page, not one mirror's link: the download
                    # picks the mirror by the category's priority order.
                    release_page = (
                        f"https://{sf}/{series_id}/{season}"
                        if season
                        else f"https://{sf}/{series_id}"
                    )
                    link = generate_download_link(
                        shared_state,
                        title,
                        release_page,
                        mb,
                        password,
                        imdb_id,
                        self.initials,
                    )
                    size_bytes = mb * 1024 * 1024

                    releases.append(
                        {
                            "details": {
                                "title": title,
                                "hostname": self.initials.lower(),
                                "imdb_id": imdb_id,
                                "link": link,
                                "size": size_bytes,
                                "date": fallback_date(
                                    self.initials,
                                    release_page + "\0" + title,
                                    candidate=(
                                        datetime.now() - timedelta(hours=1)
                                    ).strftime("%Y-%m-%d %H:%M:%S"),
                                ),
                                "source": release_page,
                            },
                            "type": "protected",
                        }
                    )
                except Exception as e:
                    debug(
                        translate(
                            "Error parsing item for '{search_string}': {e}",
                            search_string=search_string,
                            e=e,
                        )
                    )

        elapsed_time = time.time() - start_time
        debug(translate("Time taken: {elapsed_time:.2f}s", elapsed_time=elapsed_time))

        if releases:
            clear_hostname_issue(self.initials)
        return releases

    def _parse_mirrors(self, base_url, entry):
        """
        entry: a BeautifulSoup Tag for <div class="entry">
        returns a dict with:
        - name:        header text
        - season:      list of {host: link}
        - episodes:    list of {number, title, links}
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
            for a in entry.select("a.dlb.row"):
                if a.find_parent("div.list.simple"):
                    continue
                host = a.get_text(strip=True)
                if len(host) > 2:  # episode hosts are 2 chars
                    season[host] = f"{base_url}{a['href']}"

            # fallback: if mirrors are falsely missing a mirror title, return first season link as "filecrypt"
            if not season:
                fallback = next(
                    (
                        a
                        for a in entry.select("a.dlb.row")
                        if not a.find_parent("div.list.simple")
                    ),
                    None,
                )
                if fallback:
                    season["filecrypt"] = f"{base_url}{fallback['href']}"

            episodes = []
            for ep_row in entry.select("div.list.simple > div.row"):
                if "head" in ep_row.get("class", []):
                    continue

                divs = ep_row.find_all("div", recursive=False)
                number = int(divs[0].get_text(strip=True).rstrip("."))
                title = divs[1].get_text(strip=True)

                ep_links = {}
                for a in ep_row.select("div.row > a.dlb.row"):
                    host = a.get_text(strip=True)
                    full_host = host_map.get(host, host)
                    ep_links[full_host] = f"{base_url}{a['href']}"

                episodes.append({"number": number, "title": title, "links": ep_links})

            mirrors = {"name": name, "season": season, "episodes": episodes}
        except Exception as e:
            warn(translate("Error parsing mirrors: {e}", e=e))
            mark_hostname_issue(self.initials, "feed", e)

        return mirrors


check = lambda s: s.replace(
    "".join(chr((ord(c) - 97 - 7) % 26 + 97) for c in "ylhr"),
    "".join(chr((ord(c) - 97 - 7) % 26 + 97) for c in "hu"),
)


def _extract_size(text):
    match = re.match(r"(\d+(\.\d+)?) ([A-Za-z]+)", text)
    if match:
        size = match.group(1)
        unit = match.group(3)
        return {"size": size, "sizeunit": unit}
    else:
        raise ValueError(f"Invalid size format: {text}")


def _remaining_search_timeout(start_time):
    """Seconds left of the search fan-out budget, or None once it is spent."""
    if not start_time:
        return SEARCH_REQUEST_TIMEOUT_SECONDS
    remaining = SEARCH_FANOUT_DEADLINE_SECONDS - (time.time() - start_time)
    if remaining <= 0:
        return None
    return min(SEARCH_REQUEST_TIMEOUT_SECONDS, max(0.1, remaining))


def _parse_feed_date(formatted_date, item):
    published_time = item.find("div", {"class": "datime"}).get_text(strip=True)
    parsed = datetime.strptime(f"{formatted_date} {published_time}", "%Y-%m-%d %H:%M")
    return format_datetime(parsed.astimezone())
