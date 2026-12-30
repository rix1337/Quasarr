# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import time
import traceback
import xml.sax.saxutils as sax_utils
from datetime import datetime
from urllib.parse import parse_qs, urlparse
from xml.etree import ElementTree

from bottle import request

from quasarr.constants import SEARCH_FANOUT_DEADLINE_SECONDS
from quasarr.downloads import download
from quasarr.downloads.packages import delete_package, get_packages
from quasarr.downloads.packages.presentation import source_emoji, tagged_title
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.auth import require_api_key
from quasarr.providers.log import debug, error, info, warn
from quasarr.providers.utils import (
    determine_category,
    determine_search_categories,
    extract_client_type,
    has_source_capability_for_category,
    parse_payload,
)
from quasarr.providers.version import get_version
from quasarr.search import get_search_results, search_categories
from quasarr.search.sources import get_sources
from quasarr.storage.categories import get_download_categories, get_search_categories
from quasarr.storage.publish_dates import fallback_date, store_dates


def _xml_text(value):
    return sax_utils.escape(str(value or ""))


def _xml_attr(value):
    return sax_utils.quoteattr(str(value or ""))


def _log_not_submitted(title, reason):
    warn(translate("Download failed for <y>{title}</y>", title=title))
    warn(
        translate(
            "Reason for failure: {reason}",
            reason=getattr(reason, "localized", reason),
        )
    )


def setup_arr_routes(app):
    @app.get("/download/")
    @require_api_key
    def fake_nzb_file():
        payload = request.query.payload
        decoded_payload = parse_payload(payload)

        title = decoded_payload["title"]
        url = decoded_payload["url"]
        size_mb = decoded_payload["size_mb"]
        password = decoded_payload["password"] or ""
        imdb_id = decoded_payload["imdb_id"] or ""
        source_key = decoded_payload["source_key"] or ""

        # title/url/password can carry XML-significant characters (e.g. "&" in
        # 1Fichier URLs, quotes/accents in French titles), so escape those via
        # the shared helper. size_mb/imdb_id/source_key are constrained values
        # that never contain such characters.
        return (
            f"<nzb><file title={_xml_attr(title)} url={_xml_attr(url)} "
            f'size_mb="{size_mb}" password={_xml_attr(password)} '
            f'imdb_id="{imdb_id}" source_key="{source_key}"/></nzb>'
        )

    @app.post("/api")
    @require_api_key
    def download_fake_nzb_file():
        request_from = request.headers.get("User-Agent") or ""
        downloads = request.files.getall("name")
        nzo_ids = []  # naming structure for package IDs expected in newznab
        transient_reason = None

        for upload in downloads:
            file_content = upload.file.read()
            root = ElementTree.fromstring(file_content)

            title = sax_utils.unescape(root.find(".//file").attrib["title"])

            url = root.find(".//file").attrib["url"]

            size_mb = root.find(".//file").attrib["size_mb"]
            password = root.find(".//file").attrib.get("password")
            imdb_id = root.find(".//file").attrib.get("imdb_id")
            source_key = root.find(".//file").attrib.get("source_key") or None

            # Extract category from request, SABnzbd addfile expects &cat=...
            category_param = getattr(request.query, "cat", None)
            download_category = determine_category(request_from, category_param)

            info(translate("Attempting download for <y>{title}</y>", title=title))
            try:
                downloaded = download(
                    shared_state,
                    request_from,
                    download_category,
                    title,
                    url,
                    size_mb,
                    password,
                    imdb_id,
                    source_key,
                )
            except Exception as e:
                if type(e).__name__ == "TokenExpiredException":
                    warn(
                        translate(
                            "Download failed for <y>{title}</y>: MyJDownloader token expired.",
                            title=title,
                        )
                    )
                    continue
                raise e
            if downloaded.get("transient"):
                transient_reason = downloaded["reason"]
                _log_not_submitted(title, transient_reason)
                continue
            try:
                success = downloaded["success"]
                package_id = downloaded["package_id"]
                title = downloaded["title"]
                failed = downloaded.get("failed", False)

                if success and not failed:
                    info(translate("<y>{title}</y> added successfully!", title=title))
                else:
                    warn(
                        translate(
                            "<y>{title}</y> added as failed package! See log for details.",
                            title=title,
                        )
                    )

                nzo_ids.append(package_id)
            except KeyError:
                error(
                    translate(
                        "Failed to download <y>{title}</y> - no package_id returned",
                        title=title,
                    )
                )

        response = {"status": True, "nzo_ids": nzo_ids}
        if not nzo_ids:
            response["quasarr_error"] = True
            if transient_reason is not None:
                # Without an ID, only a false status tells the client to try again
                response.update(status=False, error=transient_reason)
        return response

    @app.get("/api")
    @require_api_key
    def quasarr_api():
        request_from = request.headers.get("User-Agent") or ""

        api_type = (
            "arr_download_client"
            if request.query.mode
            else "arr_indexer"
            if request.query.t
            else None
        )

        if api_type == "arr_download_client":
            # All downloaders use the same public SABnzbd response.
            try:
                mode = request.query.mode
                if mode == "auth":
                    return {"auth": "apikey"}
                elif mode == "version":
                    return {"version": f"Quasarr {get_version()}"}
                elif mode == "get_cats":
                    # Dynamic categories
                    cats = get_download_categories()
                    # SABnzbd usually returns '*' as the first category
                    if "*" not in cats:
                        cats.insert(0, "*")
                    return {"categories": cats}
                elif mode == "get_config":
                    # Dynamic categories for config
                    cats = get_download_categories()
                    cat_configs = [{"name": "*", "order": 0, "dir": ""}]
                    for i, cat in enumerate(cats):
                        if cat == "*":
                            continue
                        cat_configs.append({"name": cat, "order": i + 1, "dir": ""})

                    return {
                        "config": {
                            "misc": {"quasarr": True, "complete_dir": "/tmp/"},
                            "categories": cat_configs,
                        }
                    }
                elif mode == "fullstatus":
                    return {"status": {"quasarr": True}}
                elif mode == "addurl":
                    raw_name = getattr(request.query, "name", None)
                    if not raw_name:
                        # SABnzbd returns status: False if name is missing
                        return {"status": False, "nzo_ids": [], "quasarr_error": True}

                    # Extract category from request, SABnzbd addurl expects &cat=...
                    category_param = getattr(request.query, "cat", None)
                    download_category = determine_category(request_from, category_param)

                    try:
                        parsed = urlparse(raw_name)
                        qs = parse_qs(parsed.query)
                        payload = qs.get("payload", [None])[0]
                    except Exception as e:
                        info(translate("Invalid URL in 'name': {e}", e=e))
                        return {"status": False, "nzo_ids": [], "quasarr_error": True}
                    if not payload:
                        info(translate("Missing 'payload' parameter in URL"))
                        return {"status": False, "nzo_ids": [], "quasarr_error": True}

                    try:
                        parsed_payload = parse_payload(payload)
                    except Exception as e:
                        info(translate("Invalid payload format: {e}", e=e))
                        return {"status": False, "nzo_ids": [], "quasarr_error": True}

                    nzo_ids = []
                    info(
                        translate(
                            "Attempting download for <y>{title}</y>",
                            title=parsed_payload["title"],
                        )
                    )

                    downloaded = download(
                        shared_state,
                        request_from,
                        download_category,
                        parsed_payload["title"],
                        parsed_payload["url"],
                        parsed_payload["size_mb"],
                        parsed_payload["password"],
                        parsed_payload["imdb_id"],
                        parsed_payload["source_key"],
                    )
                    if downloaded.get("transient"):
                        _log_not_submitted(
                            parsed_payload["title"], downloaded["reason"]
                        )
                        return {
                            "status": False,
                            "nzo_ids": [],
                            "quasarr_error": True,
                            "error": downloaded["reason"],
                        }

                    try:
                        success = downloaded["success"]
                        package_id = downloaded["package_id"]
                        title = downloaded.get("title", parsed_payload["title"])
                        failed = downloaded.get("failed", False)

                        if success and not failed:
                            info(
                                translate('"{title}" added successfully!', title=title)
                            )
                        else:
                            warn(
                                translate(
                                    '"{title}" added as failed package! See log for details.',
                                    title=title,
                                )
                            )

                        nzo_ids.append(package_id)
                        return {"status": True, "nzo_ids": nzo_ids}
                    except KeyError:
                        error(
                            translate(
                                'Failed to download "{title}" - no package_id returned',
                                title=parsed_payload["title"],
                            )
                        )
                        return {"status": True, "nzo_ids": [], "quasarr_error": True}

                elif mode == "queue" or mode == "history":
                    if request.query.name and request.query.name == "delete":
                        package_id = request.query.value
                        package_title = getattr(request.query, "title", None) or None
                        deleted = delete_package(
                            shared_state,
                            package_id,
                            package_title=package_title,
                            missing_ok=True,
                        )
                        response = {"status": deleted, "nzo_ids": [package_id]}
                        if not deleted:
                            response["quasarr_error"] = True
                        return response

                    packages = get_packages(shared_state)
                    payload = {
                        "paused": False,
                        "slots": packages.get(mode, []),
                        "linkgrabber": packages.get(
                            "linkgrabber", {"is_collecting": False, "is_stopped": True}
                        ),
                    }
                    if packages.get("unavailable_backends"):
                        # Keep available jobs visible while distinguishing an incomplete
                        # read from a confirmed empty queue.
                        payload["unavailable_backends"] = packages[
                            "unavailable_backends"
                        ]
                    return {mode: payload}
            except Exception as e:
                info(translate("Error loading packages: {e}", e=e))
                info(traceback.format_exc())
            info(
                translate(
                    "[ERROR] Unknown download client request: {dict}",
                    dict={"mode": mode},
                )
            )
            return {"status": False}

        elif api_type == "arr_indexer":
            # this builds a mock Newznab API response based on Quasarr search
            try:
                mode = request.query.t
                if mode == "caps":
                    info(
                        translate(
                            "Providing indexer capability information to {request_from}",
                            request_from=request_from,
                        )
                    )

                    # Generate categories XML dynamically
                    categories_xml = ""
                    all_categories = get_search_categories()

                    # Sort categories by ID for cleaner XML
                    sorted_cats = sorted(
                        all_categories.items(), key=lambda x: int(x[0])
                    )

                    supported_categories_union = set()
                    for source in get_sources().values():
                        supported_categories_union.update(source.supported_categories)

                    for cat_id, details in sorted_cats:
                        if has_source_capability_for_category(
                            cat_id, supported_categories_union
                        ):
                            cat_name = sax_utils.escape(
                                str(details.get("name", cat_id))
                            )
                            categories_xml += (
                                f'<category id="{cat_id}" name="{cat_name}" />\n'
                            )

                    return f"""<?xml version="1.0" encoding="UTF-8"?>
                                <caps>
                                  <server 
                                    version="1.33.7" 
                                    title="Quasarr" 
                                    url="https://quasarr.indexer/" 
                                    email="support@quasarr.indexer" 
                                  />
                                  <limits max="9999" default="9999" />
                                  <registration available="no" open="no" />
                                  <searching>
                                    <search available="yes" supportedParams="q" />
                                    <tv-search available="yes" supportedParams="imdbid,season,ep" />
                                    <movie-search available="yes" supportedParams="imdbid" />
                                  </searching>
                                  <categories>
                                    {categories_xml}
                                  </categories>
                                </caps>"""

                elif mode in ["movie", "tvsearch", "book", "music", "search"]:
                    releases = []

                    # One deadline for the whole request: cache-sharing categories
                    # run one after another, so a per-run deadline would let a
                    # two-category request take twice as long as the *arr client
                    # is willing to wait.
                    request_deadline = time.time() + SEARCH_FANOUT_DEADLINE_SECONDS

                    try:
                        offset = int(getattr(request.query, "offset", 0) or 0)
                    except (AttributeError, ValueError) as e:
                        debug(translate("Error parsing offset parameter: {e}", e=e))
                        offset = 0

                    try:
                        limit = int(getattr(request.query, "limit", 9999) or 9999)
                    except (AttributeError, ValueError) as e:
                        debug(translate("Error parsing limit parameter: {e}", e=e))
                        limit = 1000

                    # Extract and normalize one or more categories from request
                    requested_cat = getattr(request.query, "cat", None)
                    requested_categories = determine_search_categories(
                        request_from, requested_cat
                    )

                    def run_search_for_categories(search_runner):
                        return search_categories(
                            requested_categories, offset, limit, search_runner
                        )

                    if mode in ["movie", "tvsearch"]:
                        imdb_id = getattr(request.query, "imdbid", "")
                        season = getattr(request.query, "season", None)
                        episode = getattr(request.query, "ep", None)
                        q = getattr(request.query, "q", None)
                        supported = False if q else True

                        if q and mode == "tvsearch" and imdb_id:
                            try:
                                episode = int(q)
                                supported = True
                            except:
                                pass

                        if supported:
                            releases = run_search_for_categories(
                                lambda category_id, request_offset, request_limit: (
                                    get_search_results(
                                        shared_state,
                                        request_from,
                                        category_id,
                                        imdb_id=imdb_id,
                                        season=season,
                                        episode=episode,
                                        offset=request_offset,
                                        limit=request_limit,
                                        deadline=request_deadline,
                                    )
                                )
                            )
                        else:
                            # sonarr expects this but we will not support non-imdbid searches
                            debug(
                                translate(
                                    "Ignoring search request from <d>{request_from}</d> - only imdbid searches are supported",
                                    request_from=request_from,
                                )
                            )

                    elif mode in ["book", "music"]:
                        author = getattr(request.query, "author", "")
                        title = getattr(request.query, "title", "")
                        search_phrase = " ".join(filter(None, [author, title]))
                        releases = run_search_for_categories(
                            lambda category_id, request_offset, request_limit: (
                                get_search_results(
                                    shared_state,
                                    request_from,
                                    category_id,
                                    search_phrase=search_phrase,
                                    offset=request_offset,
                                    limit=request_limit,
                                    deadline=request_deadline,
                                )
                            )
                        )

                    elif mode == "search":
                        if extract_client_type(request_from) in [
                            "magazarr",
                            "lidarr",
                        ]:
                            search_phrase = getattr(request.query, "q", "")
                            releases = run_search_for_categories(
                                lambda category_id, request_offset, request_limit: (
                                    get_search_results(
                                        shared_state,
                                        request_from,
                                        category_id,
                                        search_phrase=search_phrase,
                                        offset=request_offset,
                                        limit=request_limit,
                                        deadline=request_deadline,
                                    )
                                )
                            )
                        else:
                            debug(
                                translate(
                                    "Unsupported search mode '{mode}' from <d>{request_from}</d>",
                                    mode=mode,
                                    request_from=request_from,
                                )
                            )

                    else:
                        warn(
                            translate(
                                "Unknown search mode '{mode}' from <d>{request_from}</d>",
                                mode=mode,
                                request_from=request_from,
                            )
                        )

                    # XML Generation (releases are already sliced)
                    items = ""
                    now_rfc822 = datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0000")

                    releases = [release.get("details", {}) for release in releases]
                    # Sources should provide valid dates
                    pub_dates = store_dates(
                        [
                            release.get("date", "").strip()
                            or fallback_date(
                                str(release.get("hostname", "")),
                                str(release.get("source", "") or "")
                                + "\0"
                                + str(release.get("title", "")),
                                candidate=now_rfc822,
                            )
                            for release in releases
                        ]
                    )

                    for release, pub_date in zip(releases, pub_dates, strict=True):
                        # Ensure clean XML output
                        title = str(release.get("title", "") or "")
                        source = str(release.get("source", "") or "")
                        if not title:
                            debug(
                                translate(
                                    "Title missing for release from {source}",
                                    source=source,
                                )
                            )
                            continue

                        if extract_client_type(request_from) != "magazarr":
                            title = tagged_title(
                                source_emoji(release.get("hostname", "")), title
                            )

                        # The apps strip letter emoji from the raw feed text, but
                        # not when they are written as character references.
                        title_xml = (
                            _xml_text(title)
                            .encode("ascii", "xmlcharrefreplace")
                            .decode()
                        )
                        link_xml = _xml_text(release.get("link", ""))
                        source_xml = _xml_text(source)
                        pub_date_xml = _xml_text(pub_date)
                        enclosure_url = _xml_attr(release.get("link", ""))
                        enclosure_length = _xml_attr(release.get("size", 0))

                        items += f"""
                        <item>
                            <title>{title_xml}</title>
                            <guid isPermaLink="True">{link_xml}</guid>
                            <link>{link_xml}</link>
                            <comments>{source_xml}</comments>
                            <pubDate>{pub_date_xml}</pubDate>
                            <enclosure url={enclosure_url} length={enclosure_length} type="application/x-nzb" />
                        </item>"""

                    requires_placeholder_item = not getattr(
                        request.query, "imdbid", ""
                    ) and not getattr(request.query, "q", "")
                    if requires_placeholder_item and not items:
                        items = f"""
                        <item>
                            <title>No results found</title>
                            <guid isPermaLink="False">0</guid>
                            <link>https://github.com/rix1337/Quasarr</link>
                            <comments>No results matched your search criteria.</comments>
                            <pubDate>{now_rfc822}</pubDate>
                            <enclosure url="https://github.com/rix1337/Quasarr" length="0" type="application/x-nzb" />
                        </item>"""

                    return f"""<?xml version="1.0" encoding="UTF-8"?>
                                <rss>
                                    <channel>
                                        <title>Quasarr Indexer</title>
                                        <description>Quasarr Indexer API</description>
                                        <link>https://quasarr.indexer/</link>
                                        <pubDate>{now_rfc822}</pubDate>
                                        {items}
                                    </channel>
                                </rss>"""
            except Exception as e:
                error(
                    translate(
                        "Error loading search results: {e} {format_exc}",
                        e=e,
                        format_exc=traceback.format_exc(),
                    )
                )
            warn(translate("Unknown indexer request: {dict}", dict={"t": mode}))
            now_rfc822 = datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0000")
            return f"""<?xml version="1.0" encoding="UTF-8"?>
                        <rss>
                            <channel>
                                <title>Quasarr Indexer</title>
                                <description>Quasarr Indexer API</description>
                                <link>https://quasarr.indexer/</link>
                                <pubDate>{now_rfc822}</pubDate>
                            </channel>
                        </rss>"""

        warn(translate("[ERROR] Unknown general request"))
        return {"error": True}
