# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup, NavigableString

from quasarr.constants import DOWNLOAD_REQUEST_TIMEOUT_SECONDS, SHARE_HOSTERS_LOWERCASE
from quasarr.downloads.mirror_filters import mirror_allowed
from quasarr.downloads.sources.helpers.abstract_source import AbstractDownloadSource
from quasarr.i18n import LogMessage, translate
from quasarr.providers.hostname_issues import mark_hostname_issue
from quasarr.providers.log import debug, info
from quasarr.providers.sessions.bx import (
    _clean_host,
    fetch_via_requests_session,
    invalidate_session,
    retrieve_and_validate_session,
)
from quasarr.providers.utils import check_links_online_status, generate_status_url

_PLAINTEXT_URL_RE = re.compile(
    r"https?://(?:(?!https?://)[^\s<>'\"])+",
    re.IGNORECASE,
)
_TRAILING_URL_CHARS = ".,;:)]}"


class Source(AbstractDownloadSource):
    initials = "bx"

    def get_download_links(self, shared_state, url, mirrors, title, password):
        """Extract crypter/direct links and optional archive password from a BX thread."""
        requested_mirrors = {
            _normalize_mirror_name(mirror) for mirror in (mirrors or []) if mirror
        }
        host = _clean_host(
            shared_state.values["config"]("Hostnames").get(Source.initials)
        )

        sess = retrieve_and_validate_session(shared_state)
        if not sess:
            info(translate("Could not retrieve valid session for {host}", host=host))
            mark_hostname_issue(
                Source.initials, "download", LogMessage("Session error")
            )
            return {"links": [], "password": ""}

        try:
            response = fetch_via_requests_session(
                shared_state,
                method="GET",
                target_url=url,
                timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
            )

            if response.status_code != 200:
                info(
                    translate(
                        "Failed to load thread page: {url} (Status: {status_code})",
                        url=url,
                        status_code=response.status_code,
                    )
                )
                return {"links": [], "password": ""}

            soup = BeautifulSoup(response.text, "html.parser")
            posts = soup.select("article.message--post")
            if not posts:
                info(translate("Could not find any posts in thread: {url}", url=url))
                return {"links": [], "password": ""}
            posts = _posts_matching_requested_fragment(posts, url)

            fallback_links = None
            fallback_post = None

            for post_index, post in enumerate(posts):
                post_content = post.select_one("div.bbWrapper")
                if not post_content:
                    continue

                links_with_status = _extract_links(
                    post_content, host, requested_mirrors
                )
                if not links_with_status:
                    continue

                has_verifiable_links = any(link[2] for link in links_with_status)
                if not has_verifiable_links:
                    if fallback_links is None:
                        fallback_links = [
                            [link[0], link[1]] for link in links_with_status
                        ]
                        fallback_post = post_content
                        debug(
                            translate(
                                "Post #{value} has links but no status URLs, saving as fallback...",
                                value=post_index + 1,
                            )
                        )
                    continue

                online_links = check_links_online_status(
                    links_with_status, shared_state
                )
                if online_links:
                    post_info = (
                        "first post" if post_index == 0 else f"post #{post_index + 1}"
                    )
                    debug(
                        translate(
                            "Found {count} verified online link(s) in {post_info} for: {title}",
                            count=len(online_links),
                            post_info=post_info,
                            title=title,
                        )
                    )
                    return {
                        "links": online_links,
                        "password": _extract_password_from_post(post_content),
                    }

                debug(
                    translate(
                        "All links in post #{value} are offline, checking next post...",
                        value=post_index + 1,
                    )
                )

            if fallback_links:
                debug(
                    translate(
                        "No verified online links found, returning unverified fallback links for: {title}",
                        title=title,
                    )
                )
                return {
                    "links": fallback_links,
                    "password": _extract_password_from_post(fallback_post),
                }

            info(
                translate("No online download links found in any post: {url}", url=url)
            )
            return {"links": [], "password": ""}

        except Exception as e:
            info(
                translate(
                    "Error extracting download links from {url}: {e}", url=url, e=e
                )
            )
            mark_hostname_issue(Source.initials, "download", e)
            invalidate_session(shared_state)
            return {"links": [], "password": ""}


def _posts_matching_requested_fragment(posts, url):
    fragment = urlparse(url).fragment
    if not fragment:
        return posts

    normalized_fragment = _normalize_post_fragment(fragment)
    return [post for post in posts if _post_matches_fragment(post, normalized_fragment)]


def _post_matches_fragment(post, normalized_fragment):
    candidates = {
        _normalize_post_fragment(post.get("id")),
        _normalize_post_fragment(post.get("data-content")),
    }
    return normalized_fragment in candidates


def _normalize_post_fragment(fragment):
    normalized = str(fragment or "").strip().lstrip("#").lower()
    return re.sub(r"^js-", "", normalized)


def _normalize_mirror_name(name):
    if not name:
        return ""

    normalized = str(name).lower().strip()
    if "://" in normalized:
        parsed = urlparse(normalized)
        normalized = parsed.netloc or parsed.path

    if normalized.startswith("www."):
        normalized = normalized[4:]

    normalized = normalized.split("/", 1)[0].split(":", 1)[0]
    if " " in normalized:
        normalized = normalized.split()[-1]
    if "." in normalized:
        normalized = normalized.split(".", 1)[0]

    if normalized == "rg":
        return "rapidgator"
    if normalized in ("ddl", "ddlto"):
        return "ddownload"
    return normalized


def _extract_password_from_post(soup):
    """Extract archive password from post text, returning '' when omitted or explicitly none."""
    post_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()

    no_password_patterns = (
        r"(?:archiv[- ]?passwort|passwort|password|pass|pw)\s*[:=]\s*[-\u2013\u2014]?\s*"
        r"(?:kein(?:es)?(?:\s+passwort)?|wird\s+nicht\s+ben(?:\u00f6|oe|o)tigt|none|no|nicht|nein)\b",
        r"\bkein\s+(?:archiv[- ]?)?passwort\b",
    )
    for pattern in no_password_patterns:
        if re.search(pattern, post_text, re.IGNORECASE):
            debug(translate("No password required (explicitly stated)"))
            return ""

    match = re.search(
        r"\b(?:archiv[- ]?passwort|passwort|password|pass|pw)\s*[:=]\s*([^\s|<>\r\n]{2,50})",
        post_text,
        re.IGNORECASE,
    )
    if match:
        candidate = match.group(1).strip().strip(".,;")
        if candidate and not re.match(
            r"^(?:[-\u2013\u2014]+|kein(?:es)?|wird|nicht|none|no|nein|download|mirror|link|episode|info|mediainfo|spoiler|hier|click|klick)$",
            candidate,
            re.IGNORECASE,
        ):
            debug(translate("Found password: {password}", password=candidate))
            return candidate

    return ""


def _detect_supported_crypter(href):
    if re.search(r"filecrypt\.", href, re.IGNORECASE):
        return "filecrypt"
    if re.search(r"hide\.", href, re.IGNORECASE):
        return "hide"
    if re.search(r"keeplinks\.", href, re.IGNORECASE):
        return "keeplinks"
    if re.search(r"tolink\.", href, re.IGNORECASE):
        return "tolink"
    return None


def _detect_direct_hoster(href):
    parsed = urlparse(href)
    host = (parsed.netloc or "").lower().removeprefix("www.")
    hoster = _normalize_mirror_name(host)
    if hoster in SHARE_HOSTERS_LOWERCASE:
        return hoster
    return None


def _extract_mirror_name_from_link(link_element):
    link_text = link_element.get_text(" ", strip=True)
    common_non_hosters = {
        "download",
        "downloads",
        "mirror",
        "link",
        "links",
        "hier",
        "click",
        "klick",
        "code",
        "spoiler",
        "container",
    }

    if link_text and not link_text.lower().startswith("http"):
        for token in re.findall(r"[a-zA-Z0-9.-]+", link_text):
            normalized = _normalize_mirror_name(token)
            if normalized in SHARE_HOSTERS_LOWERCASE:
                return normalized

    anchors = [link_element]
    if link_element.parent and link_element.parent.name in (
        "b",
        "strong",
        "span",
        "div",
        "p",
    ):
        anchors.append(link_element.parent)

    for anchor in anchors:
        steps = 0
        for sibling in anchor.previous_siblings:
            steps += 1
            if steps > 8:
                break
            if isinstance(sibling, NavigableString):
                text = str(sibling).strip()
            elif hasattr(sibling, "get_text"):
                if getattr(sibling, "name", None) == "a" and _detect_supported_crypter(
                    sibling.get("href", "")
                ):
                    break
                text = sibling.get_text(" ", strip=True)
            else:
                continue
            if not text or len(text) > 60:
                continue
            for token in reversed(re.findall(r"[a-zA-Z0-9.-]+", text)):
                lowered = token.lower().strip(".-")
                if lowered in common_non_hosters:
                    continue
                normalized = _normalize_mirror_name(lowered)
                if normalized in SHARE_HOSTERS_LOWERCASE:
                    return normalized

    return None


def _extract_status_url_from_html(link_element, crypter_type):
    if crypter_type != "filecrypt" or not link_element:
        return None

    img = link_element.find("img")
    if img:
        for attr in ("src", "data-url"):
            url = img.get(attr, "")
            if "filecrypt.cc/Stat/" in url:
                return url

    for sibling in link_element.next_siblings:
        if not hasattr(sibling, "name") or sibling.name is None:
            continue
        if sibling.name == "a":
            break
        candidates = [sibling] if sibling.name == "img" else sibling.find_all("img")
        for image in candidates:
            for attr in ("src", "data-url"):
                url = image.get(attr, "")
                if "filecrypt.cc/Stat/" in url:
                    return url

    return None


def _build_filecrypt_status_map(soup):
    status_map = {}
    for img in soup.find_all("img"):
        status_url = None
        for attr in ("src", "data-url"):
            url = img.get(attr, "")
            if "filecrypt.cc/Stat/" in url:
                status_url = url
                break
        if not status_url:
            continue

        parent = img.parent
        prev_text = ""
        if parent:
            for prev in img.previous_siblings:
                if isinstance(prev, NavigableString) and prev.strip():
                    prev_text = prev.strip()
                    break
                if hasattr(prev, "get_text"):
                    text = prev.get_text(strip=True)
                    if text:
                        prev_text = text
                        break
            if not prev_text:
                for prev in parent.previous_siblings:
                    if hasattr(prev, "get_text"):
                        prev_text = prev.get_text(strip=True)
                    elif isinstance(prev, NavigableString):
                        prev_text = prev.strip()
                    if prev_text:
                        break

        if prev_text:
            for token in reversed(re.findall(r"[a-zA-Z0-9.-]+", prev_text)):
                normalized = _normalize_mirror_name(token)
                if (
                    normalized in SHARE_HOSTERS_LOWERCASE
                    and normalized not in status_map
                ):
                    status_map[normalized] = status_url
                    break

    return status_map


def _extract_mirror_name_from_text(text):
    text_without_urls = _PLAINTEXT_URL_RE.sub(" ", str(text or ""))
    for candidate in reversed(re.findall(r"[a-zA-Z0-9]+", text_without_urls)):
        normalized = _normalize_mirror_name(candidate)
        if normalized in SHARE_HOSTERS_LOWERCASE:
            return normalized
    return None


def _iter_plaintext_download_links(soup):
    current_mirror = None

    for text_node in soup.find_all(string=True):
        parent = getattr(text_node, "parent", None)
        if parent and (parent.name == "a" or parent.find_parent("a")):
            continue

        text = str(text_node)
        search_start = 0
        matched_url = False

        for match in _PLAINTEXT_URL_RE.finditer(text):
            matched_url = True
            prefix_mirror = _extract_mirror_name_from_text(
                text[search_start : match.start()]
            )
            if prefix_mirror:
                current_mirror = prefix_mirror

            href = match.group(0).strip().rstrip(_TRAILING_URL_CHARS)
            crypter_type = _detect_supported_crypter(href)
            if crypter_type or _detect_direct_hoster(href):
                yield href, crypter_type, current_mirror

            search_start = match.end()

        suffix = text[search_start:] if matched_url else text
        suffix_mirror = _extract_mirror_name_from_text(suffix)
        if suffix_mirror:
            current_mirror = suffix_mirror


def _extract_links(soup, host, requested_mirrors):
    links = []
    filecrypt_status_map = _build_filecrypt_status_map(soup)

    def add_link(href, crypter_type, mirror_name=None, link_element=None):
        if not href or href.startswith("/") or (host and host in href.lower()):
            return

        direct_hoster = None if crypter_type else _detect_direct_hoster(href)
        if not crypter_type and not direct_hoster:
            debug(translate("Unsupported link crypter/hoster found: {href}", href=href))
            return

        normalized_mirror = (
            direct_hoster
            if direct_hoster
            else (_normalize_mirror_name(mirror_name) if mirror_name else None)
        )
        if normalized_mirror and normalized_mirror not in SHARE_HOSTERS_LOWERCASE:
            normalized_mirror = None

        if normalized_mirror and not mirror_allowed(
            normalized_mirror, requested_mirrors
        ):
            return

        identifier = normalized_mirror if normalized_mirror else crypter_type

        status_url = None
        if crypter_type:
            status_url = _extract_status_url_from_html(link_element, crypter_type)
            if (
                not status_url
                and crypter_type == "filecrypt"
                and normalized_mirror
                and normalized_mirror in filecrypt_status_map
            ):
                status_url = filecrypt_status_map[normalized_mirror]
            if not status_url:
                status_url = generate_status_url(href, crypter_type)

        if not any(
            existing[0] == href and existing[1] == identifier for existing in links
        ):
            links.append([href, identifier, status_url])

    for link in soup.find_all("a", href=True):
        href = link.get("href", "").strip()
        crypter_type = _detect_supported_crypter(href)
        add_link(
            href,
            crypter_type,
            mirror_name=_extract_mirror_name_from_link(link),
            link_element=link,
        )

    for href, crypter_type, mirror_name in _iter_plaintext_download_links(soup):
        add_link(href, crypter_type, mirror_name=mirror_name)

    return links
