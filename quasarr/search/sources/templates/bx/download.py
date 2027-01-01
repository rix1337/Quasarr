# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
from html import unescape
from urllib.parse import urlparse, urlsplit, urlunsplit

from bs4 import BeautifulSoup, NavigableString

from quasarr.constants import DOWNLOAD_REQUEST_TIMEOUT_SECONDS, SHARE_HOSTERS_LOWERCASE
from quasarr.downloads.mirror_filters import mirror_allowed
from quasarr.downloads.sources.helpers.abstract_source import AbstractDownloadSource
from quasarr.i18n import LogMessage, translate
from quasarr.providers.hostname_issues import mark_hostname_issue
from quasarr.providers.log import debug, info, warn
from quasarr.providers.sessions.bx import (
    _clean_host,
    fetch_via_requests_session,
    invalidate_session,
    retrieve_and_validate_session,
)
from quasarr.providers.utils import (
    check_links_online_status,
    generate_status_url,
    replace_umlauts,
)

_PLAINTEXT_URL_RE = re.compile(
    r"https?://(?:(?!https?://)[^\s<>'\"])+",
    re.IGNORECASE,
)
_TRAILING_URL_CHARS = ".,;:)]}"
_MAX_EXTRA_THREAD_PAGES = 8
_AFFILIATE_PATH_RE = re.compile(r"^/free\d+(?:\.html)?/?$", re.IGNORECASE)
_POST_PATH_RE = re.compile(r"/(?:post-(\d+)|posts/(\d+))/?$", re.IGNORECASE)
_EMPTY_URL = urlsplit("")
_EMPTY_PARSED_URL = urlparse("")


def _safe_urlsplit(url: str):
    try:
        return urlsplit(str(url or ""))
    except ValueError:
        return _EMPTY_URL


def _safe_urlparse(url: str):
    try:
        return urlparse(str(url or ""))
    except ValueError:
        return _EMPTY_PARSED_URL


_UNAMBIGUOUS_PASSWORD_LABEL = (
    r"(?:archiv[- ]?passwort|entpack[- ]?passwort|rar[- ]?passwort|"
    r"7z[- ]?passwort|zip[- ]?passwort|kennwort|passwort|password)"
)
_SHORT_PASSWORD_LABEL = r"(?:pass|pw)"
_PASSWORD_LABEL_CORE = rf"(?:{_UNAMBIGUOUS_PASSWORD_LABEL}|{_SHORT_PASSWORD_LABEL})"
_PASSWORD_FIELD_RE = re.compile(
    rf"\b(?:{_UNAMBIGUOUS_PASSWORD_LABEL}(?:\s*\([^)]{{1,20}}\))?(?:\s*([:=])\s*(.*)|\s+(.*)|$)|"
    rf"{_SHORT_PASSWORD_LABEL}(?:\s*\([^)]{{1,20}}\))?\s*([:=])\s*(.*))",
    re.IGNORECASE,
)
_STANDALONE_PASSWORD_LABEL_RE = re.compile(
    rf"^{_UNAMBIGUOUS_PASSWORD_LABEL}(?:\s*\([^)]{{1,20}}\))?$",
    re.IGNORECASE,
)
_PASSWORD_SPOILER_TITLE_RE = re.compile(
    rf"^{_PASSWORD_LABEL_CORE}(?:\s*\([^)]{{1,20}}\))?\s*[:=]?\s*$",
    re.IGNORECASE,
)
_NEGATIVE_PASSWORD_PREFIX_RE = re.compile(
    r"(?:^|\b)(?:kein(?:es)?|ohne|no|without)\s+$",
    re.IGNORECASE,
)
_NEGATIVE_PASSWORD_CONTEXT_RE = re.compile(
    r"\b(?:kein(?:es)?\s+(?:(?:archiv|entpack|rar|7z|zip)[- ]?)?(?:passwort|kennwort)|"
    r"ohne\s+(?:(?:archiv|entpack|rar|7z|zip)[- ]?)?(?:passwort|kennwort)|"
    r"(?:no|without)\s+password)\b",
    re.IGNORECASE,
)
_NO_PASSWORD_PHRASE = (
    r"(?:kein(?:es|s)?(?:\s+(?:(?:archiv|entpack|rar|7z|zip)[- ]?)?(?:passwort|kennwort))?(?:\s+vorhanden)?|"
    r"ohne\s+(?:(?:archiv|entpack|rar|7z|zip)[- ]?)?(?:passwort|kennwort)|"
    r"(?:wird\s+)?nicht\s+ben(?:\u00f6|oe|o)tigt|"
    r"(?:ist\s+)?nicht\s+(?:erforderlich|vorhanden)|"
    r"(?:ist\s+)?nicht\s+n(?:\u00f6|oe|o)tig|"
    r"none|no(?:\s+password)?|nein|n/a)"
)
_EXPLICIT_NO_PASSWORD_RE = re.compile(
    rf"^(?:[-\u2013\u2014]+\s*)?{_NO_PASSWORD_PHRASE}(?:\s*[-\u2013\u2014]*)?$",
    re.IGNORECASE,
)
_SEE_OP_PASSWORD_RE = re.compile(
    r"^(?:(?:ist|steht|findet\s+sich)\s+)?"
    r"(?:(?:siehe|wie|im)\s+(?:im\s+)?(?:start[- ]?post|op|1\.\s*post|erste[nr]?\s*post|1\.\s*beitrag|ersten?\s*beitrag|threadstart|eingangs[- ]?post|oben|#1|post\s*#?1)|"
    r"post\s*#1|#1|see\s+(?:first\s+post|op))$",
    re.IGNORECASE,
)
_PROSE_PRE_PASSWORD_RE = re.compile(
    r"(?:^|\b)(?:the|a|an|this|that|your|link|"
    r"der|die|das|den|dem|ein|eine|einen|"
    r"mit|f(?:\u00fc|ue)r|und|oder|for|with|and|or)\s+$",
    re.IGNORECASE,
)
_METADATA_LABEL_NAMES = (
    r"gr(?:\u00f6|\u00f6|o)?(?:\u00df|ss)e|groesse|grosse|size|"
    r"hoster|mirror|mirrors|parts|teile|sprache|language|ton|"
    r"untertitel|subtitles|subs|audio(?:\s+(?:stream|codec))?|"
    r"video(?:\s+(?:stream|codec))?|format|codec|"
    r"aufl(?:\u00f6|oe)sung|resolution|laufzeit|dauer|runtime|"
    r"genre|genres|darsteller|cast|regie|director|jahr|year|datum|date|"
    r"quelle|source|qualit(?:\u00e4|ae)t|quali|quality|"
    r"imdb(?:\s+(?:link|score|rating))?|rating|bewertung|"
    r"nfo|media\s*nfo|mediainfo|info|infos|uploader|release|titel|title|"
    r"download|downloads|link|links|backup(?:[- ]?links)?|alt\.?\s*links|"
    r"status|seiten|pages|reup|reupload|"
    r"beschreibung|handlung|inhalt"
)
_BARE_METADATA_HEADING_NAMES = (
    rf"{_METADATA_LABEL_NAMES}|"
    r"archiv[- ]?passwort|archivpasswort|entpack[- ]?passwort|kennwort|passwort|password|pass|pw"
)
_INLINE_METADATA_SPLIT_RE = re.compile(
    rf"\s+(?:[-\u2013\u2014]\s+)?(?:{_METADATA_LABEL_NAMES})\s*[:=]",
    re.IGNORECASE,
)
_METADATA_FIELD_LABEL_RE = re.compile(
    rf"^(?:{_METADATA_LABEL_NAMES})\s*[:=]",
    re.IGNORECASE,
)
_BARE_METADATA_HEADING_RE = re.compile(
    rf"^(?:{_BARE_METADATA_HEADING_NAMES})\s*[:=]?\s*$",
    re.IGNORECASE,
)
_DECORATIVE_WRAP_STRIP_CHARS = " \t-:|.!?<>«»[]()*~_="
_METADATA_VALUE_HEADING_RE = re.compile(
    r"^(?:"
    r"\d+(?:[.,]\d+)?\s*(?:[kmgt]i?b)\b(?:\s*/\s*\d+\s*(?:parts?|teile?))?|"
    r"(?:ca\.?\s*)?\d+(?:[.,]\d+)?\s*(?:min\.?|minuten|minutes|std\.?|h|sec)\b|"
    r"\d+(?:[.,]\d+)?\s*/\s*10(?:\s*\([^)]*\))?|"
    r"[va]_[a-z0-9/_-]+|"
    r"(?:ac-?3|e-?ac-?3|dts(?:-?hd)?|aac|mp3|flac|hevc|avc|x264|x265|h\.?264|h\.?265)"
    r")$",
    re.IGNORECASE,
)
_TECHNICAL_MEDIA_SPEC_RE = re.compile(
    r"(?:\b\d{3,4}\s*[x\u00d7]\s*\d{3,4}\b|"
    r"\b\d+(?:[.,]\d+)?\s*(?:fps|kb/?s|kbps|mb/?s|mbps|hz|khz)\b)",
    re.IGNORECASE,
)
_REPEATED_PASSWORD_SPLIT_RE = re.compile(
    rf"\s+[-\u2013\u2014]\s+{_PASSWORD_LABEL_CORE}(?:\s*\([^)]{{1,20}}\))?\s*[:=]",
    re.IGNORECASE,
)
_PROSE_CONTINUATION_WORDS = {
    "auf",
    "bild",
    "fuer",
    "für",
    "im",
    "image",
    "in",
    "ist",
    "oben",
    "spoiler",
    "steht",
    "unter",
    "unten",
    "wird",
}
_NON_PASSWORD_TOKENS = {
    "benoetigt",
    "benötigt",
    "click",
    "download",
    "downloads",
    "episode",
    "erforderlich",
    "hier",
    "info",
    "klick",
    "link",
    "links",
    "mediainfo",
    "mirror",
    "noetig",
    "nötig",
    "spoiler",
    "vorhanden",
}

_COLLECTION_THREAD_KEYWORDS = {
    "collection",
    "diverse",
    "jahresthema",
    "multipack",
    "pakete",
    "sammelthema",
    "sammelthread",
    "sammlung",
}
_BOILERPLATE_TITLE_TOKENS = {
    "1080i",
    "1080p",
    "2160p",
    "3d",
    "480p",
    "4k",
    "576p",
    "720p",
    "aac",
    "ac3",
    "and",
    "audio",
    "av1",
    "avi",
    "azw3",
    "bdrip",
    "bluray",
    "cbr",
    "cbz",
    "complete",
    "complett",
    "cut",
    "das",
    "dd",
    "ddp",
    "ddp5",
    "der",
    "deutsch",
    "die",
    "dir",
    "divx",
    "dl",
    "dolby",
    "dubbed",
    "dv",
    "dvd",
    "dvdrip",
    "eac3",
    "english",
    "englisch",
    "epub",
    "extended",
    "flac",
    "for",
    "from",
    "gekuerzt",
    "german",
    "h264",
    "h265",
    "hd",
    "hdr",
    "hdr10",
    "hdtv",
    "hevc",
    "hq",
    "im",
    "in",
    "internal",
    "komplett",
    "mit",
    "mkv",
    "ml",
    "mobi",
    "mp3",
    "mp4",
    "multi",
    "nfo",
    "of",
    "ogg",
    "on",
    "opus",
    "pages",
    "pdf",
    "proper",
    "readnfo",
    "remastered",
    "repack",
    "retail",
    "sd",
    "seiten",
    "subbed",
    "the",
    "to",
    "true",
    "truehd",
    "tvrip",
    "uhd",
    "unabridged",
    "uncut",
    "und",
    "ungekuerzt",
    "vision",
    "vom",
    "web",
    "webdl",
    "webrip",
    "with",
    "x264",
    "x265",
    "xvid",
}
_GENERIC_HEADING_PHRASES = {
    "audio",
    "beschreibung",
    "chapters",
    "click",
    "container",
    "cover",
    "dead",
    "dead link",
    "dead op",
    "download",
    "downloads",
    "fixed",
    "general",
    "handlung",
    "hier",
    "info",
    "infos",
    "inhalt",
    "klick",
    "link",
    "links",
    "mediainfo",
    "menu",
    "mirror",
    "mirrors",
    "nfo",
    "offline",
    "old",
    "online",
    "op",
    "original",
    "pass",
    "passwort",
    "password",
    "plot",
    "pw",
    "reup",
    "reupload",
    "sample",
    "screen",
    "screenshots",
    "spoiler",
    "story",
    "text",
    "tracklist",
    "trailer",
    "update",
    "video",
    "wieder online",
}
_GENERIC_REPLY_CHATTER_RE = re.compile(
    r"^(?:"
    r"(?:fresh\s+|new\s+)?re-?up(?:load)?(?:\s+(?:online|auf\s+\w+|by\s+\w+|fix|fixed|fertig))?|"
    r"(?:mirror|links?)\s+(?:online|added|hinzugef(?:\u00fc|ue)gt|erneuert|neu|wieder\s+da|gefixt)|"
    r"wieder\s+online|viel\s+spa(?:\u00df|ss).*|danke|thx|thanks|please\s+reupload|down\b.*"
    r")$",
    re.IGNORECASE,
)
_PROSE_OR_NFO_PREFIX_RE = re.compile(
    r"^(?:handlung|inhalt|beschreibung|plot|story|complete\s+name|unique\s+id|"
    r"writing\s+(?:application|library)|bit\s*rate|overall\s+bit\s*rate|"
    r"frame\s*rate|display\s+aspect|codec(?:\s+id)?|compression\s+mode|"
    r"sampling\s+rate|stream\s+size|note|hinweis|anmerkung|quelle)\s*[:\-]",
    re.IGNORECASE,
)
_CONVERSATIONAL_CHATTER_RE = re.compile(
    r"\b(?:viel\s+spa(?:\u00df|ss)|beim\s+anschauen|links?\s+wurden\s+erneuert|"
    r"wurden\s+erneuert|neuer\s+mirror|hier\s+der\s+reup(?:load)?|"
    r"neu\s+hochgeladen|neu\s+geuppt|habe\s+es\s+neu|link\s+gefixt)\b",
    re.IGNORECASE,
)
_PLAIN_RELEASE_HINT_RE = re.compile(
    r"\b(?:19|20)\d{2}\b|\b(?:2160p|1080[pi]|720p|576p|480p|bluray|blu-?ray|"
    r"web-?dl|webdl|webrip|x264|x265|h\.?264|h\.?265|hevc|av1|mp3|flac|aac|"
    r"pdf|epub|ddp5)\b",
    re.IGNORECASE,
)
_NUMBERED_ID_RE = re.compile(
    r"\b(pack|part|teil|nr|no|heft|ausgabe|issue|vol|volume|disc|cd|band|folge)\s*[.#-]?\s*0*(\d{1,4})\b",
    re.IGNORECASE,
)
_ID_KEY_ALIASES = {
    "no": "nr",
    "volume": "vol",
}
_BARE_ARCHIVE_PART_RE = re.compile(
    r"^(?:part|teil|cd|disc|dvd|bd)\s*0*\d+(?:\s*(?:of|von|/)\s*0*\d+)?\s*:?$",
    re.IGNORECASE,
)
_GENERIC_URL_STEM_RE = re.compile(
    r"^(?:part\d+|r\d{2}|file\d*|download\d*|archive\d*|sample|old|new|mirror\d*|reup)$",
    re.IGNORECASE,
)
_OPAQUE_ID_RE = re.compile(r"^[A-Za-z0-9]{6,}$")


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
            request_url = url.split("#", 1)[0]
            response = fetch_via_requests_session(
                shared_state,
                method="GET",
                target_url=request_url,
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

            thread_title = _extract_thread_title(soup)
            last_page = _extract_last_thread_page(soup)
            requested_post_id = _extract_requested_post_id(url)

            op_post_loaded = False
            op_post_cache = None
            initial_url = getattr(response, "url", None) or url
            if _is_page_one_soup(soup, initial_url):
                op_post_loaded = True
                op_post_cache = posts[0]

            reference_soup = soup
            reference_url = initial_url

            def get_op_post():
                nonlocal op_post_loaded, op_post_cache
                if op_post_loaded:
                    return op_post_cache
                op_post_loaded = True
                page1_url = _canonical_thread_page1_url(
                    reference_soup, reference_url, host=host
                )
                if not page1_url:
                    return None
                page1_resp = fetch_via_requests_session(
                    shared_state,
                    method="GET",
                    target_url=page1_url,
                    timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                )
                if page1_resp.status_code != 200:
                    return None
                page1_soup = BeautifulSoup(page1_resp.text, "html.parser")
                page1_posts = page1_soup.select("article.message--post")
                if page1_posts:
                    op_post_cache = page1_posts[0]
                return op_post_cache

            if requested_post_id:
                targeted_posts = _posts_matching_post_id(posts, requested_post_id)
                if not targeted_posts and last_page > 1 and host:
                    post_num = requested_post_id.removeprefix("post-")
                    if post_num.isdigit():
                        jump_resp = fetch_via_requests_session(
                            shared_state,
                            method="GET",
                            target_url=f"https://{host}/posts/{post_num}/",
                            timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                        )
                        if jump_resp.status_code == 200:
                            jump_soup = BeautifulSoup(jump_resp.text, "html.parser")
                            reference_soup = jump_soup
                            reference_url = (
                                getattr(jump_resp, "url", None)
                                or f"https://{host}/posts/{post_num}/"
                            )
                            if not thread_title:
                                thread_title = _extract_thread_title(jump_soup)
                            targeted_posts = _posts_matching_post_id(
                                jump_soup.select("article.message--post"),
                                requested_post_id,
                            )

                if not targeted_posts:
                    info(
                        translate(
                            "No online download links found in any post: {url}",
                            url=url,
                        )
                    )
                    return {"links": [], "password": ""}

                resolved, fallback, _ = _resolve_posts_on_page(
                    targeted_posts,
                    host,
                    requested_mirrors,
                    shared_state,
                    title,
                    thread_title=thread_title,
                    thread_url=url,
                    op_post_getter=get_op_post,
                    is_targeted=True,
                )
                if resolved:
                    return resolved
                if fallback:
                    return {
                        "links": fallback[0],
                        "password": _resolve_post_password(
                            fallback[1],
                            get_op_post,
                            section_soup=fallback[2],
                            outside_soup=fallback[3],
                        ),
                    }
                info(
                    translate(
                        "No online download links found in any post: {url}", url=url
                    )
                )
                return {"links": [], "password": ""}

            # Unpinned thread URL: check page 1 first, preserving OP direct-link
            # fallback separately from later reply reuploads.
            op_fallback = None
            reply_fallback = None
            page1_has_conflicting_titles = False

            for post_index, post in enumerate(posts):
                is_op = post_index == 0
                links_with_status, sec_soup, out_soup, conflict = (
                    _extract_matching_post_links(
                        post,
                        host,
                        requested_mirrors,
                        title,
                        is_op=is_op,
                        thread_title=thread_title,
                        thread_url=url,
                        page1_has_conflicting_titles=page1_has_conflicting_titles,
                    )
                )
                if conflict:
                    page1_has_conflicting_titles = True
                if not links_with_status:
                    continue

                has_verifiable_links = any(link[2] for link in links_with_status)
                if not has_verifiable_links:
                    plain_links = [[link[0], link[1]] for link in links_with_status]
                    if is_op:
                        op_fallback = (plain_links, post, sec_soup, out_soup)
                    else:
                        reply_fallback = (plain_links, post, sec_soup, out_soup)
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
                    post_info = "first post" if is_op else f"post #{post_index + 1}"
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
                        "password": _resolve_post_password(
                            post,
                            get_op_post,
                            section_soup=sec_soup,
                            outside_soup=out_soup,
                        ),
                    }

                debug(
                    translate(
                        "All links in post #{value} are offline, checking next post...",
                        value=post_index + 1,
                    )
                )

            # Multi-page thread: inspect later pages from newest to oldest so
            # recent reuploads win first when page 1 is dead or missing mirrors.
            newest_later_fallback = None
            if last_page > 1:
                for page_num in _candidate_later_pages(last_page):
                    page_url = _thread_page_url(url, page_num)
                    page_resp = fetch_via_requests_session(
                        shared_state,
                        method="GET",
                        target_url=page_url,
                        timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
                    )
                    if page_resp.status_code != 200:
                        continue

                    page_soup = BeautifulSoup(page_resp.text, "html.parser")
                    page_posts = list(
                        reversed(page_soup.select("article.message--post"))
                    )
                    resolved, page_fallback, _ = _resolve_posts_on_page(
                        page_posts,
                        host,
                        requested_mirrors,
                        shared_state,
                        title,
                        thread_title=thread_title,
                        thread_url=url,
                        op_post_getter=get_op_post,
                        page1_has_conflicting_titles=page1_has_conflicting_titles,
                    )
                    if resolved:
                        return resolved
                    if newest_later_fallback is None and page_fallback is not None:
                        newest_later_fallback = page_fallback

            chosen_fallback = newest_later_fallback or reply_fallback or op_fallback
            if chosen_fallback:
                debug(
                    translate(
                        "No verified online links found, returning unverified fallback links for: {title}",
                        title=title,
                    )
                )
                return {
                    "links": chosen_fallback[0],
                    "password": _resolve_post_password(
                        chosen_fallback[1],
                        get_op_post,
                        section_soup=chosen_fallback[2],
                        outside_soup=chosen_fallback[3],
                    ),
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


def _resolve_posts_on_page(
    posts,
    host,
    requested_mirrors,
    shared_state,
    title,
    *,
    thread_title="",
    thread_url="",
    op_post_getter=None,
    page1_has_conflicting_titles=False,
    is_targeted=False,
):
    fallback = None
    had_conflict = False
    for post_index, post in enumerate(posts):
        links_with_status, sec_soup, out_soup, conflict = _extract_matching_post_links(
            post,
            host,
            requested_mirrors,
            title,
            is_op=False,
            thread_title=thread_title,
            thread_url=thread_url,
            page1_has_conflicting_titles=page1_has_conflicting_titles,
            is_targeted=is_targeted,
        )
        if conflict:
            had_conflict = True
        if not links_with_status:
            continue

        has_verifiable_links = any(link[2] for link in links_with_status)
        if not has_verifiable_links:
            if fallback is None:
                fallback = (
                    [[link[0], link[1]] for link in links_with_status],
                    post,
                    sec_soup,
                    out_soup,
                )
                debug(
                    translate(
                        "Post #{value} has links but no status URLs, saving as fallback...",
                        value=post_index + 1,
                    )
                )
            continue

        online_links = check_links_online_status(links_with_status, shared_state)
        if online_links:
            post_info = "first post" if post_index == 0 else f"post #{post_index + 1}"
            debug(
                translate(
                    "Found {count} verified online link(s) in {post_info} for: {title}",
                    count=len(online_links),
                    post_info=post_info,
                    title=title,
                )
            )
            return (
                {
                    "links": online_links,
                    "password": _resolve_post_password(
                        post,
                        op_post_getter,
                        section_soup=sec_soup,
                        outside_soup=out_soup,
                    ),
                },
                fallback,
                had_conflict,
            )

        debug(
            translate(
                "All links in post #{value} are offline, checking next post...",
                value=post_index + 1,
            )
        )

    return None, fallback, had_conflict


def _extract_thread_title(soup):
    title_elem = soup.select_one("h1.p-title-value")
    if title_elem:
        cloned = BeautifulSoup(str(title_elem), "html.parser")
        for badge in cloned.select("span.label, span.label-append, a.labelLink"):
            badge.decompose()
        text = unescape(re.sub(r"\s+", " ", cloned.get_text(" ", strip=True))).strip()
        if text:
            return text

    og_title = soup.select_one('meta[property="og:title"][content]')
    if og_title:
        text = unescape(str(og_title.get("content") or "")).strip()
        if text:
            return text

    if soup.title:
        text = unescape(soup.title.get_text(" ", strip=True)).strip()
        if text:
            return text

    return ""


def _is_page_one_soup(soup, current_url):
    current_nav = soup.select_one(".pageNav-page--current")
    if current_nav:
        return current_nav.get_text(" ", strip=True) == "1"

    path = _safe_urlsplit(current_url).path or ""
    page_match = re.search(r"/page-(\d+)/?$", path, re.IGNORECASE)
    if page_match:
        return int(page_match.group(1)) == 1
    if re.search(r"/(?:post-\d+|posts/\d+)/?$", path, re.IGNORECASE):
        return False
    return True


def _canonical_thread_page1_url(soup, fallback_url, host=""):
    canonical_elem = soup.select_one('link[rel="canonical"][href]')
    candidate = canonical_elem.get("href", "").strip() if canonical_elem else ""
    if not candidate:
        og_elem = soup.select_one('meta[property="og:url"][content]')
        candidate = og_elem.get("content", "").strip() if og_elem else ""
    if candidate:
        if candidate.startswith("/") and host:
            candidate = f"https://{host}{candidate}"
        return _thread_page_url(candidate, 1)
    return _thread_page_url(fallback_url, 1)


def _extract_last_thread_page(soup):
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


def _candidate_later_pages(last_page):
    pages = list(range(last_page, 1, -1))
    if len(pages) <= _MAX_EXTRA_THREAD_PAGES:
        return pages
    newest = list(range(last_page, last_page - 6, -1))
    earliest = [3, 2]
    return list(dict.fromkeys([*newest, *(p for p in earliest if p > 1)]))


def _thread_page_url(thread_url, page_num):
    split_url = _safe_urlsplit(thread_url)
    path = re.sub(r"/(?:post-\d+|page-\d+)/?$", "", split_url.path.rstrip("/"))
    if page_num > 1:
        path = f"{path}/page-{page_num}"
    else:
        path = f"{path}/"
    return urlunsplit((split_url.scheme, split_url.netloc, path, split_url.query, ""))


def _extract_requested_post_id(url):
    parsed = _safe_urlparse(url)
    if parsed.fragment:
        normalized = _normalize_post_fragment(parsed.fragment)
        if normalized:
            return normalized

    path_match = _POST_PATH_RE.search(parsed.path or "")
    if path_match:
        post_num = path_match.group(1) or path_match.group(2)
        return f"post-{post_num}"

    return ""


def _posts_matching_post_id(posts, normalized_fragment):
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


def _prepare_post_body(post, *, strip_spoiler_buttons=True):
    content = (
        post.select_one("div.bbWrapper")
        if hasattr(post, "select_one") and post.select_one("div.bbWrapper")
        else post
    )
    soup = BeautifulSoup(str(content), "html.parser")
    if strip_spoiler_buttons:
        for button in soup.select("button.bbCodeSpoiler-button, .bbCodeSpoiler-button"):
            title_elem = button.select_one(".bbCodeSpoiler-button-title") or button
            raw_btn = _strip_zero_width(title_elem.get_text(" ", strip=True)).strip()
            cleaned_btn = re.sub(
                r"^(?:spoiler\s*[:\-]?\s*)|(?:\s*[:\-]?\s*spoiler)$",
                "",
                raw_btn,
                flags=re.IGNORECASE,
            ).strip()
            if _PASSWORD_SPOILER_TITLE_RE.match(cleaned_btn):
                replacement = soup.new_tag("span")
                replacement.string = "Passwort:\n"
                button.replace_with(replacement)
            else:
                button.decompose()
    return soup


def _is_attributed_quote(element):
    if element.get("data-quote") or element.get("data-source"):
        return True
    return bool(element.select_one(".bbCodeBlock-title, .bbCodeBlock-sourceJump"))


def _own_post_content(post, *, strip_spoiler_buttons=True):
    soup = _prepare_post_body(post, strip_spoiler_buttons=strip_spoiler_buttons)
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


def _unattributed_quote_boxes(post, *, strip_spoiler_buttons=True):
    soup = _prepare_post_body(post, strip_spoiler_buttons=strip_spoiler_buttons)
    boxes = []
    for quote in soup.select("blockquote, .bbCodeBlock--quote"):
        if _is_attributed_quote(quote):
            continue
        boxes.append(BeautifulSoup(str(quote), "html.parser"))
    return boxes


def _attributed_quote_boxes(post):
    soup = _prepare_post_body(post)
    boxes = []
    for quote in soup.select("blockquote, .bbCodeBlock--quote"):
        if not _is_attributed_quote(quote):
            continue
        boxes.append(BeautifulSoup(str(quote), "html.parser"))
    return boxes


def _is_same_post(post_a, post_b):
    if post_a is post_b:
        return True
    id_a = (
        _normalize_post_fragment(post_a.get("data-content") or post_a.get("id"))
        if hasattr(post_a, "get")
        else ""
    )
    id_b = (
        _normalize_post_fragment(post_b.get("data-content") or post_b.get("id"))
        if hasattr(post_b, "get")
        else ""
    )
    return bool(id_a and id_a == id_b)


def _normalize_mirror_name(name):
    if not name:
        return ""

    normalized = str(name).lower().strip()
    if "://" in normalized:
        parsed = _safe_urlparse(normalized)
        normalized = parsed.netloc or parsed.path

    if normalized.startswith("www."):
        normalized = normalized[4:]

    normalized = re.sub(r":\d+$", "", normalized.split("/", 1)[0]).strip()
    if " " in normalized:
        ignored_tokens = {
            "auf",
            "bei",
            "download",
            "downloads",
            "hoster",
            "link",
            "links",
            "mirror",
            "mirrors",
            "via",
        }
        tokens = [
            re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", part) for part in normalized.split()
        ]
        for token in tokens:
            if not token or token in ignored_tokens:
                continue
            candidate = token.split(".", 1)[0]
            if candidate == "rg":
                return "rapidgator"
            if candidate in ("ddl", "ddlto"):
                return "ddownload"
            if candidate in SHARE_HOSTERS_LOWERCASE:
                return candidate
        meaningful = [t for t in tokens if t and t not in ignored_tokens]
        normalized = meaningful[-1] if meaningful else tokens[-1]
    elif ":" in normalized:
        normalized = normalized.split(":", 1)[0]

    if "." in normalized:
        normalized = normalized.split(".", 1)[0]

    if normalized == "rg":
        return "rapidgator"
    if normalized in ("ddl", "ddlto"):
        return "ddownload"
    return normalized


def _extract_password_match_parts(match):
    if match.group(1) is not None:
        return True, match.group(2) or ""
    if match.group(4) is not None:
        return True, match.group(5) or ""
    return False, match.group(3) or ""


def _strip_zero_width(text):
    return re.sub(r"[\u200b\u200c\u200d\ufeff]", "", str(text or ""))


def _is_explicit_no_password(text):
    cleaned = _strip_zero_width(text).strip()
    if not cleaned:
        return False
    if re.fullmatch(r"[-\u2013\u2014]+", cleaned):
        return True
    stripped_punct = cleaned.rstrip(".!?:;").strip()
    if not stripped_punct:
        return False
    if _EXPLICIT_NO_PASSWORD_RE.match(stripped_punct):
        return True

    # Split compound expressions like "Kein Passwort / wird nicht benötigt"
    # while keeping "n/a" intact.
    parts = re.split(
        r"\s*[,;]\s*|\s+[-\u2013\u2014]+\s+|(?<!\bn)/(?!a\b)",
        stripped_punct,
        flags=re.IGNORECASE,
    )
    parts = [part.strip().rstrip(".!?:;").strip() for part in parts if part.strip()]
    return len(parts) > 1 and all(
        _EXPLICIT_NO_PASSWORD_RE.match(part) for part in parts
    )


def _is_see_op_password(text):
    cleaned = _strip_zero_width(text).strip().lstrip("(").rstrip(".!?:;)").strip()
    if not cleaned:
        return False
    return bool(_SEE_OP_PASSWORD_RE.match(cleaned))


def _has_image_password(soup, raw_soup=None):
    spoiler_root = raw_soup if raw_soup is not None else soup
    for spoiler in spoiler_root.select(".bbCodeSpoiler"):
        button = spoiler.select_one(
            ".bbCodeSpoiler-button-title, button.bbCodeSpoiler-button, .bbCodeSpoiler-button"
        )
        if button:
            button_text = _strip_zero_width(button.get_text(" ", strip=True)).strip()
            button_text_clean = re.sub(
                r"^\s*spoiler\s*[:\-]?\s*", "", button_text, flags=re.IGNORECASE
            ).strip()
            if _PASSWORD_SPOILER_TITLE_RE.match(button_text_clean):
                content = spoiler.select_one(".bbCodeSpoiler-content") or spoiler
                imgs = [
                    img
                    for img in content.find_all("img")
                    if "filecrypt.cc/Stat/"
                    not in (img.get("src") or img.get("data-url") or "")
                ]
                if imgs:
                    content_clone = BeautifulSoup(str(content), "html.parser")
                    for btn in content_clone.select(
                        "button.bbCodeSpoiler-button, .bbCodeSpoiler-button"
                    ):
                        btn.decompose()
                    if not _strip_zero_width(
                        content_clone.get_text(" ", strip=True)
                    ).strip():
                        return True

    for text_node in soup.find_all(string=True):
        parent = getattr(text_node, "parent", None)
        if parent and parent.name in ("script", "style"):
            continue
        node_text = _strip_zero_width(str(text_node))
        for segment in re.split(r"\s+\|\s+|\t+|\r?\n", node_text):
            seg = segment.strip()
            if not seg:
                continue
            match = _PASSWORD_FIELD_RE.search(seg)
            if not match:
                continue
            prefix = seg[: match.start()]
            if _NEGATIVE_PASSWORD_PREFIX_RE.search(prefix):
                continue
            has_sep, rest = _extract_password_match_parts(match)
            if not has_sep and _PROSE_PRE_PASSWORD_RE.search(prefix):
                continue
            if rest.strip():
                continue
            if not node_text.rstrip().endswith(seg.rstrip()):
                continue
            for element in text_node.next_elements:
                if isinstance(element, NavigableString):
                    cleaned = _strip_zero_width(str(element)).strip(" \t\r\n\xa0:=")
                    if cleaned:
                        break
                elif getattr(element, "name", None) == "img":
                    src = element.get("src") or element.get("data-url") or ""
                    if "filecrypt.cc/Stat/" in src:
                        continue
                    return True
                elif getattr(element, "name", None) in ("hr", "blockquote"):
                    break

    return False


def _parse_password_info(soup, raw_soup=None):
    if _has_image_password(soup, raw_soup=raw_soup):
        warn(
            translate(
                "BX post contains an image-based password which cannot be read automatically"
            )
        )
        return "", "image"

    raw_text = _strip_zero_width(soup.get_text("\n"))
    explicit_empty = False
    saw_see_op = False
    pending_multiline_label = False
    unseparated_found = None

    def evaluate_rest(rest_text, *, has_sep=True, allow_found=True):
        nonlocal explicit_empty, saw_see_op
        candidate = _REPEATED_PASSWORD_SPLIT_RE.split(rest_text, maxsplit=1)[0]
        candidate = re.split(r"\s*\|\s*|\t+", candidate, maxsplit=1)[0]
        candidate = _INLINE_METADATA_SPLIT_RE.split(candidate, maxsplit=1)[0]
        candidate = re.sub(r"(?:^|\s+)https?://\S+.*$", "", candidate, flags=re.I)
        candidate = candidate.strip()

        if not candidate:
            return None

        if _is_explicit_no_password(candidate):
            explicit_empty = True
            return None

        if _is_see_op_password(candidate):
            saw_see_op = True
            return None

        if not allow_found:
            return None

        if len(candidate) > 80:
            return None

        first_word = candidate.split()[0].lower().rstrip(":=.,!?")
        if not has_sep and first_word in _PROSE_CONTINUATION_WORDS:
            return None

        if candidate.lower().rstrip(":=") in _NON_PASSWORD_TOKENS:
            return None

        debug(translate("Found password: {password}", password=candidate))
        return candidate

    for line in raw_text.splitlines():
        stripped_line = line.strip()
        if not stripped_line:
            continue

        if pending_multiline_label:
            pending_multiline_label = False
            if (
                not _PASSWORD_FIELD_RE.search(stripped_line)
                and not _METADATA_FIELD_LABEL_RE.match(stripped_line)
                and not re.match(r"^https?://", stripped_line, re.IGNORECASE)
            ):
                resolved = evaluate_rest(stripped_line, has_sep=True)
                if resolved is not None:
                    return resolved, "found"
                continue

        segments = re.split(r"\s+\|\s+|\t+", stripped_line)
        for seg_idx, segment in enumerate(segments):
            seg_clean = segment.strip()
            if not seg_clean:
                continue

            found_positive_match = False
            for match in _PASSWORD_FIELD_RE.finditer(seg_clean):
                prefix = seg_clean[: match.start()]
                if _NEGATIVE_PASSWORD_PREFIX_RE.search(prefix):
                    continue
                found_positive_match = True
                has_sep, rest = _extract_password_match_parts(match)
                rest = rest.strip()
                prose_pre = not has_sep and bool(_PROSE_PRE_PASSWORD_RE.search(prefix))
                if not rest:
                    if prose_pre:
                        continue
                    if seg_idx == len(segments) - 1 and (
                        has_sep or _STANDALONE_PASSWORD_LABEL_RE.match(seg_clean)
                    ):
                        pending_multiline_label = True
                    continue
                resolved = evaluate_rest(
                    rest, has_sep=has_sep, allow_found=not prose_pre
                )
                if resolved is not None:
                    if has_sep:
                        return resolved, "found"
                    if unseparated_found is None:
                        unseparated_found = resolved

            if not found_positive_match and _NEGATIVE_PASSWORD_CONTEXT_RE.search(
                seg_clean
            ):
                explicit_empty = True

    if unseparated_found is not None:
        return unseparated_found, "found"
    if explicit_empty:
        debug(translate("No password required (explicitly stated)"))
        return "", "explicit_none"
    if saw_see_op:
        return "", "see_op"

    return "", "omitted"


def _parse_password_fields(soup):
    value, status = _parse_password_info(soup)
    if status == "found":
        return value
    if status == "explicit_none":
        return ""
    return None


def _extract_password_info_from_post(post):
    """Extract (password, status) where status is found/explicit_none/see_op/image/omitted."""
    own_soup = _own_post_content(post)
    raw_own_soup = _own_post_content(post, strip_spoiler_buttons=False)
    value, status = _parse_password_info(own_soup, raw_soup=raw_own_soup)
    if status != "omitted":
        return value, status

    clean_boxes = _unattributed_quote_boxes(post)
    raw_boxes = _unattributed_quote_boxes(post, strip_spoiler_buttons=False)
    for box, raw_box in zip(clean_boxes, raw_boxes, strict=False):
        box_val, box_status = _parse_password_info(box, raw_soup=raw_box)
        if box_status != "omitted":
            return box_val, box_status

    return "", "omitted"


def _extract_password_from_post(post):
    """Extract archive password from the post's own content without stripping punctuation."""
    value, _ = _extract_password_info_from_post(post)
    return value


def _resolve_post_password(
    post, op_post_getter=None, *, section_soup=None, outside_soup=None
):
    if section_soup is not None:
        sec_val, sec_status = _parse_password_info(section_soup)
        if sec_status == "found":
            return sec_val
        if sec_status in ("explicit_none", "image"):
            return ""
        status = sec_status
        if status == "omitted" and outside_soup is not None:
            out_val, out_status = _parse_password_info(outside_soup)
            if out_status == "found":
                return out_val
            if out_status in ("explicit_none", "image"):
                return ""
            status = out_status
    else:
        val, status = _extract_password_info_from_post(post)
        if status == "found":
            return val
        if status in ("explicit_none", "image"):
            return ""

    if status in ("see_op", "omitted") and op_post_getter is not None:
        op_post = op_post_getter()
        if op_post is not None and not _is_same_post(op_post, post):
            op_val, op_status = _extract_password_info_from_post(op_post)
            if op_status == "found":
                return op_val

    return ""


def _soup_has_any_supported_url(soup):
    for link in soup.find_all("a", href=True):
        href = link.get("href", "").strip()
        if _detect_supported_crypter(href) or _detect_direct_hoster(href):
            return True
    for match in _PLAINTEXT_URL_RE.finditer(soup.get_text(" ")):
        href = match.group(0).strip().rstrip(_TRAILING_URL_CHARS)
        if _detect_supported_crypter(href) or _detect_direct_hoster(href):
            return True
    return False


def _normalize_for_match(text):
    cleaned = replace_umlauts(unescape(_strip_zero_width(text))).lower()
    cleaned = re.sub(r"\bc\s*['`\u00b4\u2019]?\s*t\b", "ct", cleaned)
    cleaned = re.sub(r"\bgermany\b", "deutschland", cleaned)
    cleaned = re.sub(r"\baustria\b", "oesterreich", cleaned)
    cleaned = re.sub(r"\bswitzerland\b", "schweiz", cleaned)
    cleaned = re.sub(
        r"\b(2160p|1080p|1080i|720p|576p|480p|bluray|blu-?ray|web-?dl|webdl|webrip|web|dvdrip|hdtv|bdrip|x264|x265|h\.?264|h\.?265|hevc|av1|xvid|divx|mp3|flac|aac|ac3|eac3|dts(?:-?hd)?|truehd|atmos)-[a-z0-9]+\b",
        r"\1",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(?:ddp?|ac3|eac3|dts(?:-?hd)?|aac)\s*[257](?:\.[01])?\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\b[hx]\.?26[45]\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bweb-?dl\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bblu-?ray\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\btrue-?pdf\b", " ", cleaned, flags=re.IGNORECASE)
    return cleaned


def _extract_season_episode(text):
    norm = _normalize_for_match(text)
    full_match = re.search(r"\bs0*(\d{1,3})e0*(\d{1,3})\b", norm)
    if full_match:
        return int(full_match.group(1)), int(full_match.group(2))
    season_match = re.search(r"\bs0*(\d{1,3})\b", norm)
    if season_match:
        return int(season_match.group(1)), None
    return None


def _extract_numbered_identifiers(text):
    norm = _normalize_for_match(text)
    ids = set()
    for match in _NUMBERED_ID_RE.finditer(norm):
        key = _ID_KEY_ALIASES.get(match.group(1).lower(), match.group(1).lower())
        ids.add((key, int(match.group(2))))
    return ids


def _extract_years_and_ranges(text):
    norm = _normalize_for_match(text)
    ranges = []
    for match in re.finditer(
        r"\b((?:19|20)\d{2})\s*[-\u2013\u2014/]\s*((?:19|20)\d{2})\b", norm
    ):
        y1, y2 = int(match.group(1)), int(match.group(2))
        if y1 <= y2:
            ranges.append((y1, y2))
    years = {int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", norm)}
    return years, ranges


def _core_title_tokens(text):
    norm = _normalize_for_match(text)
    norm = re.sub(r"\bs\d{1,3}(?:e\d{1,3})?\b", " ", norm)
    norm = re.sub(r"[^a-z0-9]+", " ", norm)
    tokens = []
    for tok in norm.split():
        if tok in _BOILERPLATE_TITLE_TOKENS:
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", tok):
            continue
        if tok.isdigit():
            tok = str(int(tok))
        tokens.append(tok)
    return set(tokens)


def _is_generic_heading_or_chatter(text):
    cleaned = _strip_zero_width(text).strip(_DECORATIVE_WRAP_STRIP_CHARS)
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in _GENERIC_HEADING_PHRASES:
        return True
    if _BARE_METADATA_HEADING_RE.match(cleaned):
        return True
    if _METADATA_VALUE_HEADING_RE.match(cleaned):
        return True
    if _TECHNICAL_MEDIA_SPEC_RE.search(cleaned) and not (
        _extract_season_episode(cleaned) or _extract_numbered_identifiers(cleaned)
    ):
        return True
    if _NEGATIVE_PASSWORD_CONTEXT_RE.match(cleaned) or _EXPLICIT_NO_PASSWORD_RE.match(
        cleaned
    ):
        return True
    if _GENERIC_REPLY_CHATTER_RE.match(cleaned):
        return True
    if _PROSE_OR_NFO_PREFIX_RE.match(cleaned):
        return True
    if _CONVERSATIONAL_CHATTER_RE.search(cleaned):
        return True
    if re.fullmatch(r"(?:mirror|links?)\s*\d*", lowered):
        return True
    if _BARE_ARCHIVE_PART_RE.match(cleaned):
        return True
    normalized_mirror = _normalize_mirror_name(cleaned)
    if normalized_mirror in SHARE_HOSTERS_LOWERCASE and len(cleaned.split()) <= 3:
        return True
    if _detect_supported_crypter(lowered):
        return True
    return False


def _looks_like_plain_release_line(text):
    cleaned = re.sub(r"\s+", " ", _strip_zero_width(text)).strip(" -:|")
    if not cleaned or len(cleaned) < 3 or len(cleaned) > 180:
        return False
    if cleaned.endswith(("!", "?")):
        return False
    if re.search(r"https?://", cleaned, re.IGNORECASE):
        return False
    if _PASSWORD_FIELD_RE.search(cleaned) or _NEGATIVE_PASSWORD_CONTEXT_RE.search(
        cleaned
    ):
        return False
    if _METADATA_FIELD_LABEL_RE.match(cleaned):
        return False
    if _is_generic_heading_or_chatter(cleaned):
        return False
    if _extract_numbered_identifiers(cleaned):
        return True
    if _extract_season_episode(cleaned) is not None:
        return True
    if re.search(r"\b[A-Za-z0-9]+(?:[._][A-Za-z0-9-]+){2,}\b", cleaned):
        return True
    if _PLAIN_RELEASE_HINT_RE.search(cleaned) and len(cleaned.split()) <= 14:
        return True
    return False


def _is_section_release_heading(text):
    cleaned = re.sub(r"\s+", " ", _strip_zero_width(text)).strip(" -:|")
    if not cleaned or len(cleaned) < 3 or len(cleaned) > 180:
        return False
    if re.search(r"https?://", cleaned, re.IGNORECASE):
        return False
    if _METADATA_FIELD_LABEL_RE.match(cleaned) or _PASSWORD_FIELD_RE.match(cleaned):
        return False
    if _is_generic_heading_or_chatter(cleaned):
        return False
    if _BARE_ARCHIVE_PART_RE.match(cleaned):
        return False
    return bool(_core_title_tokens(cleaned) or _extract_numbered_identifiers(cleaned))


def _partition_plain_text_sections(own_soup):
    line_headings = []
    for text_node in own_soup.find_all(string=True):
        parent = getattr(text_node, "parent", None)
        if parent and (
            parent.name in ("script", "style", "a")
            or parent.find_parent("a")
            or parent.find_parent(class_="bbCodeSpoiler")
        ):
            continue
        for raw_line in _strip_zero_width(str(text_node)).splitlines():
            cleaned = re.sub(r"\s+", " ", raw_line).strip(" -:|")
            if _looks_like_plain_release_line(cleaned) and _is_section_release_heading(
                cleaned
            ):
                line_headings.append(cleaned)

    if len(line_headings) < 2:
        return [], own_soup

    preamble_chunks = []
    section_chunks = [[] for _ in line_headings]
    footer_chunks = []
    current_idx = None
    in_footer = False

    def append_chunk(chunk):
        if in_footer:
            footer_chunks.append(chunk)
        elif current_idx is None:
            preamble_chunks.append(chunk)
        else:
            section_chunks[current_idx].append(chunk)

    def node_contains_heading(node):
        for text_node in node.find_all(string=True):
            parent = getattr(text_node, "parent", None)
            if parent and (
                parent.name in ("script", "style", "a")
                or parent.find_parent("a")
                or parent.find_parent(class_="bbCodeSpoiler")
            ):
                continue
            for raw_line in _strip_zero_width(str(text_node)).splitlines():
                cleaned = re.sub(r"\s+", " ", raw_line).strip(" -:|")
                if cleaned in line_headings:
                    return True
        return False

    def walk_lines(node):
        nonlocal current_idx, in_footer
        for child in list(getattr(node, "children", [])):
            if isinstance(child, NavigableString):
                parent = getattr(child, "parent", None)
                if parent and (
                    parent.name in ("script", "style", "a")
                    or parent.find_parent("a")
                    or parent.find_parent(class_="bbCodeSpoiler")
                ):
                    append_chunk(str(child))
                    continue
                for raw_part in str(child).splitlines(keepends=True):
                    cleaned = re.sub(r"\s+", " ", _strip_zero_width(raw_part)).strip(
                        " -:|"
                    )
                    next_idx = 0 if current_idx is None else current_idx + 1
                    if (
                        next_idx < len(line_headings)
                        and cleaned == line_headings[next_idx]
                    ):
                        current_idx = next_idx
                        in_footer = False
                    append_chunk(raw_part)
                continue

            child_name = getattr(child, "name", None)
            if (
                current_idx == len(line_headings) - 1
                and child_name == "hr"
                and not in_footer
            ):
                last_soup = BeautifulSoup(
                    "".join(section_chunks[current_idx]), "html.parser"
                )
                if _soup_has_any_supported_url(last_soup):
                    in_footer = True
                    append_chunk(str(child))
                    continue

            if child_name in ("a", "br", "hr", "img") or child.find_parent(
                class_="bbCodeSpoiler"
            ):
                append_chunk(str(child))
                continue

            if node_contains_heading(child):
                walk_lines(child)
            else:
                append_chunk(str(child))

    walk_lines(own_soup)

    sections = [
        (heading_text, BeautifulSoup("".join(chunks), "html.parser"))
        for heading_text, chunks in zip(line_headings, section_chunks, strict=True)
    ]
    sections_with_links = sum(
        1 for _, sec_soup in sections if _soup_has_any_supported_url(sec_soup)
    )
    if sections_with_links < 2:
        return [], own_soup

    outside_soup = BeautifulSoup(
        "".join(preamble_chunks + footer_chunks), "html.parser"
    )
    return sections, outside_soup


def _partition_post_sections(post_soup):
    own_soup = (
        _own_post_content(post_soup)
        if getattr(post_soup, "name", None) == "article"
        or (hasattr(post_soup, "select_one") and post_soup.select_one("div.bbWrapper"))
        else BeautifulSoup(str(post_soup), "html.parser")
    )

    headings = []
    heading_ids = set()
    for elem in own_soup.find_all(["h1", "h2", "h3", "h4", "strong", "b"]):
        if any(id(parent) in heading_ids for parent in elem.parents):
            continue
        if elem.find_parent("a") or elem.find_parent(class_="bbCodeSpoiler"):
            continue
        text = re.sub(r"\s+", " ", elem.get_text(" ", strip=True)).strip(" -:|")
        if _is_section_release_heading(text):
            headings.append((elem, text))
            heading_ids.add(id(elem))

    if len(headings) < 2:
        return _partition_plain_text_sections(own_soup)

    heading_index_by_id = {id(elem): idx for idx, (elem, _) in enumerate(headings)}
    preamble_chunks = []
    section_chunks = [[] for _ in headings]
    footer_chunks = []
    current_idx = None
    in_footer = False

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
        nonlocal current_idx, in_footer
        for child in list(getattr(node, "children", [])):
            if isinstance(child, NavigableString):
                html_str = str(child)
                if in_footer:
                    footer_chunks.append(html_str)
                elif current_idx is None:
                    preamble_chunks.append(html_str)
                else:
                    section_chunks[current_idx].append(html_str)
                continue

            child_id = id(child)
            if child_id in heading_index_by_id:
                current_idx = heading_index_by_id[child_id]
                in_footer = False
                section_chunks[current_idx].append(str(child))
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
                in_footer = False
                section_chunks[current_idx].append(str(child))
                continue

            if (
                current_idx == len(headings) - 1
                and getattr(child, "name", None) == "hr"
            ):
                last_soup = BeautifulSoup(
                    "".join(section_chunks[current_idx]), "html.parser"
                )
                if _soup_has_any_supported_url(last_soup):
                    in_footer = True
                    footer_chunks.append(str(child))
                    continue

            html_str = str(child)
            if in_footer:
                footer_chunks.append(html_str)
            elif current_idx is None:
                preamble_chunks.append(html_str)
            else:
                section_chunks[current_idx].append(html_str)

    walk(own_soup)

    sections = []
    for (_, heading_text), chunks in zip(headings, section_chunks, strict=True):
        sec_soup = BeautifulSoup("".join(chunks), "html.parser")
        sections.append((heading_text, sec_soup))

    sections_with_links = sum(
        1 for _, sec_soup in sections if _soup_has_any_supported_url(sec_soup)
    )
    if sections_with_links < 2:
        return _partition_plain_text_sections(own_soup)

    outside_soup = BeautifulSoup(
        "".join(preamble_chunks + footer_chunks), "html.parser"
    )
    return sections, outside_soup


def _meaningful_url_filename(url):
    raw_url = str(url or "").strip()
    if not raw_url or _detect_supported_crypter(raw_url):
        return ""
    if not _detect_direct_hoster(raw_url):
        return ""
    parsed = _safe_urlsplit(raw_url)
    path = parsed.path or ""
    if not path or path == "/" or _AFFILIATE_PATH_RE.match(path):
        return ""
    if path.lower().startswith(("/folder/", "/openlinks")):
        return ""
    filename = path.rstrip("/").rsplit("/", 1)[-1]
    if not filename:
        return ""
    stem = re.sub(
        r"(?:\.part\d+)?\.(?:rar|zip|7z|r\d{2}|pdf|epub|azw3|mobi|mp3|flac|mkv|mp4|avi|html?)$",
        "",
        filename,
        flags=re.IGNORECASE,
    )
    stem = re.sub(r"\.part\d+$", "", stem, flags=re.IGNORECASE).strip()
    if not stem or _GENERIC_URL_STEM_RE.match(stem):
        return ""
    if _OPAQUE_ID_RE.match(stem) and not re.search(r"s\d+e\d+", stem, re.IGNORECASE):
        return ""
    if (
        not re.search(r"[._\-\s]", stem)
        and len(stem) >= 8
        and not re.search(r"(?:19|20)\d{2}", stem)
    ):
        return ""
    return re.sub(r"[._]+", " ", stem).strip()


def _extract_release_candidates_from_soup(soup):
    candidates = []

    def add_candidate(raw_text):
        cleaned = re.sub(r"\s+", " ", _strip_zero_width(raw_text)).strip(" -:|")
        if not cleaned or len(cleaned) < 3 or len(cleaned) > 180:
            return
        if re.search(r"https?://", cleaned, re.IGNORECASE):
            return
        if _PASSWORD_FIELD_RE.match(cleaned) or _NEGATIVE_PASSWORD_CONTEXT_RE.match(
            cleaned
        ):
            return
        if _METADATA_FIELD_LABEL_RE.match(cleaned):
            # Keep explicit Titel/Title/Release lines' values via explicit check below.
            return
        if _is_generic_heading_or_chatter(cleaned):
            return
        if cleaned not in candidates:
            candidates.append(cleaned)

    for elem in soup.select("h1, h2, h3, h4, strong, b"):
        if elem.find_parent("a") or elem.find_parent(class_="bbCodeSpoiler"):
            continue
        add_candidate(elem.get_text(" ", strip=True))

    raw_text = _strip_zero_width(soup.get_text("\n"))
    for line in raw_text.splitlines()[:10]:
        stripped = line.strip()
        if not stripped:
            continue
        title_field_match = re.match(
            r"^(?:titel|title|release|ausgabe|name)\s*[:=]\s*(.+)$",
            stripped,
            re.IGNORECASE,
        )
        if title_field_match:
            add_candidate(title_field_match.group(1))
            continue
        if (
            _PASSWORD_FIELD_RE.search(stripped)
            or _NEGATIVE_PASSWORD_CONTEXT_RE.search(stripped)
            or _METADATA_FIELD_LABEL_RE.match(stripped)
        ):
            continue
        # Only inspect plain lines if they look like a release title/identifier,
        # never prose, NFO metadata, or conversational chatter.
        trimmed = _INLINE_METADATA_SPLIT_RE.split(stripped, maxsplit=1)[0]
        trimmed = re.split(r"\s*\|\s*", trimmed, maxsplit=1)[0]
        if _looks_like_plain_release_line(trimmed):
            add_candidate(trimmed)

    for link in soup.find_all("a", href=True):
        link_text = link.get_text(" ", strip=True)
        if link_text and not link_text.lower().startswith("http"):
            if not _is_generic_heading_or_chatter(link_text):
                add_candidate(link_text)
        url_name = _meaningful_url_filename(link.get("href", ""))
        if url_name:
            add_candidate(url_name)

    for match in _PLAINTEXT_URL_RE.finditer(raw_text):
        href = match.group(0).strip().rstrip(_TRAILING_URL_CHARS)
        url_name = _meaningful_url_filename(href)
        if url_name:
            add_candidate(url_name)

    return candidates


def _compare_candidate_to_title(
    candidate, title, *, thread_title="", allow_missing_year=False
):
    """Return ('match', True) or ('conflict', False) or ('neutral', False)."""
    title_ids = _extract_numbered_identifiers(title)
    cand_ids = _extract_numbered_identifiers(candidate)
    title_numbers = {
        int(n) for n in re.findall(r"\b0*(\d{1,4})\b", _normalize_for_match(title))
    }

    for key, num in cand_ids:
        matching_key_nums = {t_num for t_key, t_num in title_ids if t_key == key}
        if matching_key_nums:
            if num not in matching_key_nums:
                return "conflict"
        elif key in (
            "pack",
            "nr",
            "heft",
            "ausgabe",
            "issue",
            "vol",
            "band",
            "folge",
        ):
            if num not in title_numbers:
                return "conflict"

    for key, t_num in title_ids:
        matching_cand_nums = {c_num for c_key, c_num in cand_ids if c_key == key}
        if matching_cand_nums and t_num not in matching_cand_nums:
            return "conflict"

    title_se = _extract_season_episode(title)
    cand_se = _extract_season_episode(candidate)
    if title_se and cand_se:
        if title_se[0] != cand_se[0]:
            return "conflict"
        if (
            title_se[1] is not None
            and cand_se[1] is not None
            and title_se[1] != cand_se[1]
        ):
            return "conflict"
        if (title_se[1] is None) != (cand_se[1] is None):
            return "conflict"

    title_years, _ = _extract_years_and_ranges(title)
    cand_years, cand_ranges = _extract_years_and_ranges(candidate)
    if title_years and cand_years and not (title_years & cand_years):
        covered_by_range = any(
            y1 <= t_year <= y2 for t_year in title_years for y1, y2 in cand_ranges
        )
        if not covered_by_range:
            return "conflict"
    elif title_years and not cand_years and not allow_missing_year and thread_title:
        # Check thread_title year if candidate omits year
        tt_years, tt_ranges = _extract_years_and_ranges(thread_title)
        if tt_years and not (title_years & tt_years):
            covered = any(
                y1 <= t_year <= y2 for t_year in title_years for y1, y2 in tt_ranges
            )
            if not covered:
                return "conflict"

    title_core = _core_title_tokens(title)
    cand_core = _core_title_tokens(candidate)
    if not title_core or not cand_core:
        if cand_ids and title_ids and cand_ids == title_ids:
            return "match"
        return "neutral"

    if title_core.issubset(cand_core):
        return "match"

    # Allow thread_title to supply publication tokens for magazine/Jahresthema headings like "Nr. 02"
    if thread_title and cand_core.issubset(title_core):
        thread_core = _core_title_tokens(thread_title)
        if title_core.issubset(cand_core | thread_core):
            return "match"

    if allow_missing_year and cand_core.issubset(title_core):
        return "match"

    return "conflict"


def _extract_thread_slug(url):
    path = _safe_urlsplit(url).path or ""
    match = re.search(r"/thema/([^/]+?)(?:\.\d+)?(?:/|$)", path, re.IGNORECASE)
    if not match:
        return ""
    return re.sub(r"[-_]+", " ", match.group(1)).strip()


def _is_single_release_thread(
    title, thread_title, thread_url, page1_has_conflicting_titles
):
    if page1_has_conflicting_titles:
        return False
    context_label = thread_title or _extract_thread_slug(thread_url)
    if not context_label:
        return False

    norm_ctx = _normalize_for_match(context_label)
    norm_title = _normalize_for_match(title)
    for kw in _COLLECTION_THREAD_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", norm_ctx) and not re.search(
            rf"\b{re.escape(kw)}\b", norm_title
        ):
            return False

    return (
        _compare_candidate_to_title(
            context_label, title, allow_missing_year=(not bool(thread_title))
        )
        == "match"
    )


def _post_matches_requested_title(
    post,
    title,
    *,
    is_op=False,
    thread_title="",
    thread_url="",
    page1_has_conflicting_titles=False,
    is_targeted=False,
):
    """Return (matches: bool, declared_conflict: bool)."""
    if not str(title or "").strip():
        return True, False

    own_soup = _own_post_content(post)
    candidates = _extract_release_candidates_from_soup(own_soup)

    if candidates:
        statuses = [
            _compare_candidate_to_title(cand, title, thread_title=thread_title)
            for cand in candidates
        ]
        if "match" in statuses:
            return True, False
        if "conflict" in statuses:
            return False, True

    # No own release title/identifier declared in post body.
    if is_targeted:
        return True, False

    if is_op:
        if not thread_title:
            return True, False
        if _compare_candidate_to_title(thread_title, title) != "conflict":
            return True, False

    if _is_single_release_thread(
        title, thread_title, thread_url, page1_has_conflicting_titles
    ):
        return True, False

    # Attributed quote fallback ONLY when reply declares no own release title/identifier
    if not candidates:
        for quote_box in _attributed_quote_boxes(post):
            quote_candidates = _extract_release_candidates_from_soup(quote_box)
            for q_cand in quote_candidates:
                if (
                    _compare_candidate_to_title(
                        q_cand, title, thread_title=thread_title
                    )
                    == "match"
                ):
                    return True, False

    return False, False


def _extract_matching_post_links(
    post,
    host,
    requested_mirrors,
    title,
    *,
    is_op=False,
    thread_title="",
    thread_url="",
    page1_has_conflicting_titles=False,
    is_targeted=False,
):
    """Return (links_with_status, section_soup, outside_soup, declared_conflict)."""
    own_soup = _own_post_content(post)
    sections, outside_soup = _partition_post_sections(own_soup)

    if sections and str(title or "").strip():
        matching_links = []
        matching_sec_soups = []
        for heading_text, sec_soup in sections:
            heading_status = _compare_candidate_to_title(
                heading_text, title, thread_title=thread_title
            )
            if heading_status == "match":
                sec_links = _extract_links(sec_soup, host, requested_mirrors)
                matching_sec_soups.append(sec_soup)
                for item in sec_links:
                    if not any(
                        ex[0] == item[0] and ex[1] == item[1] for ex in matching_links
                    ):
                        matching_links.append(item)

        if matching_sec_soups:
            combined_sec = (
                matching_sec_soups[0]
                if len(matching_sec_soups) == 1
                else BeautifulSoup(
                    "".join(str(s) for s in matching_sec_soups), "html.parser"
                )
            )
            return matching_links, combined_sec, outside_soup, False
        return [], None, None, True

    matches, conflict = _post_matches_requested_title(
        post,
        title,
        is_op=is_op,
        thread_title=thread_title,
        thread_url=thread_url,
        page1_has_conflicting_titles=page1_has_conflicting_titles,
        is_targeted=is_targeted,
    )
    if not matches:
        return [], None, None, conflict

    return (
        _extract_links_from_post(post, host, requested_mirrors),
        None,
        None,
        False,
    )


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
    parsed = _safe_urlparse(href)
    host = (parsed.netloc or "").lower().removeprefix("www.")
    path = parsed.path or ""
    if not path or path == "/":
        return None
    if _AFFILIATE_PATH_RE.match(path):
        return None
    if path.lower().startswith(("/folder/", "/openlinks")):
        return None

    hoster = _normalize_mirror_name(host)
    if hoster in SHARE_HOSTERS_LOWERCASE:
        return hoster
    return None


def _extract_mirror_name_from_link(link_element):
    link_text = link_element.get_text(" ", strip=True)
    common_non_hosters = {
        "click",
        "code",
        "container",
        "download",
        "downloads",
        "hier",
        "klick",
        "link",
        "links",
        "mirror",
        "spoiler",
    }

    if link_text and not link_text.lower().startswith("http"):
        for token in re.findall(r"[a-zA-Z0-9.-]+", link_text):
            normalized = _normalize_mirror_name(token)
            if normalized in SHARE_HOSTERS_LOWERCASE:
                return normalized

    anchors = [link_element]
    if link_element.parent and link_element.parent.name in (
        "b",
        "div",
        "p",
        "span",
        "strong",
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
                if getattr(sibling, "name", None) == "a" and (
                    _detect_supported_crypter(sibling.get("href", ""))
                    or _detect_direct_hoster(sibling.get("href", ""))
                ):
                    break
                text = sibling.get_text(" ", strip=True)
            else:
                continue
            if not text or len(text) > 60:
                continue
            if (
                getattr(sibling, "name", None) in ("p", "div")
                and (
                    text.endswith(("!", "?")) or _CONVERSATIONAL_CHATTER_RE.search(text)
                )
                and ":" not in text
            ):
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


def _extract_links_from_post(post, host, requested_mirrors):
    own_soup = _own_post_content(post)
    own_links = _extract_links(own_soup, host, requested_mirrors)
    if own_links:
        return own_links

    for box in _unattributed_quote_boxes(post):
        box_links = _extract_links(box, host, requested_mirrors)
        if box_links:
            return box_links

    return []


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
