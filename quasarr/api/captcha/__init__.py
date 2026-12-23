# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from urllib.parse import quote, unquote, urlsplit

from bottle import HTTPResponse, redirect, request, response

from quasarr.api.captcha.custom_userscript import custom_user_js
from quasarr.downloads import fail, submit_final_download_urls
from quasarr.downloads.backends import submission_ready
from quasarr.downloads.linkcrypters.hide import (
    HideEpisodeError,
    confirm_hide_episode_selection,
)
from quasarr.downloads.mirror_filters import link_priority_rank
from quasarr.downloads.packages import delete_package
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.auth import (
    browser_action_token,
    public_endpoint,
    require_api_key,
    require_browser_action,
)
from quasarr.providers.log import debug, error, info, trace
from quasarr.providers.notifications import update_release_notification
from quasarr.providers.notifications.helpers.notification_types import NotificationType
from quasarr.providers.statistics import StatsHelper
from quasarr.search.sources.helpers.custom_source import USERSCRIPT_MIRROR
from quasarr.storage.categories import (
    get_download_category_from_package_id,
    get_download_category_mirrors,
)
from quasarr.storage.config import Config
from quasarr.web import captcha as view
from quasarr.web.actions import confirm_delete
from quasarr.web.userscript import SCRIPTS, render_userscript


def check_package_exists(package_id):
    stored = shared_state.get_db("protected").retrieve(package_id)
    if not stored:
        raise HTTPResponse(
            status=404,
            body=view.result("Package not found or already solved."),
            content_type="text/html",
        )
    return stored


# the SponsorsHelper hint appears for users above these manual CAPTCHA counts
SPONSORS_HINT_DAY = 10
SPONSORS_HINT_MONTH = 50
SECONDS_PER_MANUAL_CAPTCHA = 30


def setup_captcha_routes(app):
    def mark_manual_package_failed(package_id, title, reason):
        protected_release = None
        try:
            raw_data = shared_state.get_db("protected").retrieve(package_id)
            protected_release = json.loads(raw_data) if raw_data else None
        except Exception as e:
            info(
                translate(
                    'Error reading protected package "{package_id}" for manual failure: {e}',
                    package_id=package_id,
                    e=e,
                )
            )
        if isinstance(protected_release, dict) and protected_release.get("title"):
            title = protected_release["title"]
        fail(title, package_id, shared_state, reason=reason)
        try:
            shared_state.get_db("protected").delete(package_id)
        except Exception as e:
            info(
                translate(
                    'Error deleting protected package "{package_id}" after manual failure: {e}',
                    package_id=package_id,
                    e=e,
                )
            )
        update_release_notification(
            shared_state,
            protected_release or {"title": title},
            NotificationType.FAILED,
            details={"reason": reason},
        )
        return view.result("Package marked as failed.", reason)

    def render_manual_failure(reason):
        return view.result("Could not collect links", reason)

    def get_hide_episode_confirmation():
        season_values = request.query.getall("season")
        episode_values = request.query.getall("episode")
        if len(season_values) != 1 or len(episode_values) != 1:
            return {"season": None, "episode": None}
        season = season_values[0]
        episode = episode_values[0]
        try:
            season = int(season)
            episode = int(episode)
        except (TypeError, ValueError):
            pass
        return {"season": season, "episode": episode}

    def is_userscript_link(link):
        return (
            isinstance(link, (list, tuple))
            and len(link) > 1
            and link[1] == USERSCRIPT_MIRROR
        )

    def is_al_link(link):
        url = link[0] if isinstance(link, (list, tuple)) else link
        mirror = link[1] if isinstance(link, (list, tuple)) and len(link) > 1 else ""
        if str(mirror).lower() == "al":
            return True
        al = shared_state.values["config"]("Hostnames").get("al")
        return bool(al and al.lower() in str(url).lower())

    def is_he_link(link):
        url = link[0] if isinstance(link, (list, tuple)) else link
        mirror = link[1] if isinstance(link, (list, tuple)) and len(link) > 1 else ""
        if str(mirror).lower() == "he":
            return True

        he = shared_state.values["config"]("Hostnames").get("he")
        return bool(he and he.lower() in str(url).lower())

    def is_junkies_link(link):
        url = link[0] if isinstance(link, (list, tuple)) else link
        mirror = link[1] if isinstance(link, (list, tuple)) and len(link) > 1 else ""
        if mirror == "junkies":
            return True
        config = shared_state.values["config"]("Hostnames")
        return any(
            host and host in url for host in (config.get("sj"), config.get("dj"))
        )

    def ordered_links(package_id, links):
        # Order the links to open by the category's mirror-whitelist:
        # the whitelist order is the priority ranking. Without an explicit
        # whitelist, fall back to the legacy rapidgator-first default.
        mirror_priority = []
        try:
            category = get_download_category_from_package_id(package_id)
            mirror_priority = get_download_category_mirrors(category, lowercase=True)
        except Exception:
            mirror_priority = []
        if mirror_priority:
            return sorted(
                links, key=lambda link: link_priority_rank(link, mirror_priority)
            )
        return sorted(links, key=lambda link: "rapidgator" not in link[1].lower())

    @app.get("/captcha")
    def check_captcha():
        if not submission_ready(shared_state):
            return view.result("Downloader disconnected", remaining=False)

        protected = shared_state.get_db("protected").retrieve_all_titles()
        if not protected:
            return view.empty()
        # Check if a specific package_id was requested
        requested_package_id = request.query.get("package_id")
        package = None

        if requested_package_id:
            # Find the specific package
            for p in protected:
                if p[0] == requested_package_id:
                    package = p
                    break

        # Fall back to first package if not found or not specified
        if package is None:
            package = protected[0]

        package_id = package[0]
        data = json.loads(package[1])
        prioritized_links = ordered_links(package_id, data["links"])
        # Keep the existing route and query key without putting secrets in browser history.
        payload = {"package_id": package_id}
        encoded_payload = urlsafe_b64encode(json.dumps(payload).encode()).decode()

        has_userscript_links = any(
            is_userscript_link(link) for link in prioritized_links
        )
        has_junkies_links = any(is_junkies_link(link) for link in prioritized_links)
        has_al_links = any(is_al_link(link) for link in prioritized_links)
        has_he_links = any(is_he_link(link) for link in prioritized_links)

        # Hide uses nested arrays like FileCrypt: [["url", "mirror"]]
        has_hide_links = any(
            ("hide." in link[0] if isinstance(link, (list, tuple)) else "hide." in link)
            for link in prioritized_links
        )

        # KeepLinks uses nested arrays like FileCrypt: [["url", "mirror"]]
        has_keeplinks_links = any(
            (
                "keeplinks." in link[0]
                if isinstance(link, (list, tuple))
                else "keeplinks." in link
            )
            for link in prioritized_links
        )

        # ToLink uses nested arrays like FileCrypt: [["url", "mirror"]]
        has_tolink_links = any(
            (
                "tolink." in link[0]
                if isinstance(link, (list, tuple))
                else "tolink." in link
            )
            for link in prioritized_links
        )
        if has_userscript_links:
            debug(translate("Redirecting to the page for the user's own userscript"))
            redirect(f"/captcha/custom?data={quote(encoded_payload)}")
        elif has_al_links:
            debug(translate("Redirecting to AL CAPTCHA"))
            redirect(f"/captcha/al?data={quote(encoded_payload)}")
        elif has_hide_links:
            debug(translate("Redirecting to Hide page"))
            redirect(f"/captcha/hide?data={quote(encoded_payload)}")
        elif has_junkies_links:
            debug(translate("Redirecting to Junkies CAPTCHA"))
            redirect(f"/captcha/junkies?data={quote(encoded_payload)}")
        elif has_he_links:
            debug(translate("Redirecting to HE CAPTCHA"))
            redirect(f"/captcha/he?data={quote(encoded_payload)}")
        elif has_keeplinks_links:
            debug(translate("Redirecting to KeepLinks CAPTCHA"))
            redirect(f"/captcha/keeplinks?data={quote(encoded_payload)}")
        elif has_tolink_links:
            debug(translate("Redirecting to ToLink CAPTCHA"))
            redirect(f"/captcha/tolink?data={quote(encoded_payload)}")
        else:
            debug(translate("Redirecting to FileCrypt CAPTCHA"))
            redirect(f"/captcha/filecrypt?data={quote(encoded_payload)}")

    def render_captcha_success_page(title, link_count, package_id):
        return view.result(
            "CAPTCHA solved and submitted to your downloader.",
            title,
            success=True,
            clear=package_id,
            count=link_count,
            remaining=bool(shared_state.get_db("protected").retrieve_all_titles()),
        )

    def render_provider(provider_type):
        response.set_header("Cache-Control", "no-store")
        response.set_header("Referrer-Policy", "no-referrer")
        # Old links contain the whole serialized package. Only trust the pending
        # record for the destination and credentials, including on bookmarked URLs.
        try:
            payload = json.loads(
                urlsafe_b64decode(unquote(request.query.get("data") or ""))
            )
            package_id = payload["package_id"]
            if not isinstance(package_id, str) or not package_id:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return view.result("Could not open this package.")
        package = json.loads(check_package_exists(package_id))
        title = package["title"]
        password = package.get("password") or ""
        links = package.get("links", [])
        if not links:
            return view.result("No valid links found.")
        link = ordered_links(package_id, links)[0]
        url = link[0] if isinstance(link, (tuple, list)) else link
        if not isinstance(url, str) or urlsplit(url).scheme not in {"https", "http"}:
            return view.result("No valid links found.")

        # Generate userscript URL with transfer params
        base_url = request.urlparts.scheme + "://" + request.urlparts.netloc
        transfer_url = f"{base_url}/captcha/quick-transfer"

        extra_params = ""
        if provider_type == "junkies" and is_junkies_link(link):
            junkies_user = Config("JUNKIES").get("user")
            junkies_pass = Config("JUNKIES").get("password")
            if junkies_user and junkies_pass:
                extra_params = (
                    f"&jk_user={quote(junkies_user)}&jk_pass={quote(junkies_pass)}"
                )
        if provider_type == "al":
            source_data = package.get("source_data") or {}
            release_id = source_data.get("release_id")
            episode = source_data.get("episode")
            if release_id not in (None, ""):
                extra_params += f"&quasarr_release_id={quote(str(release_id))}"
            if episode not in (None, ""):
                extra_params += f"&quasarr_episode={quote(str(episode))}"

        separator = "&" if "?" in url else "?"
        if provider_type == "he":
            # HE redirects every query string away; the fragment survives
            url = url.split("#", 1)[0]
            separator = "#"
        url_with_quick_transfer_params = (
            f"{url}{separator}"
            f"transfer_url={quote(transfer_url)}&"
            f"pkg_id={quote(package_id)}&"
            f"pkg_title={quote(title)}&"
            f"pkg_pass={quote(password)}"
            f"{extra_params}"
        )

        packages = [
            (key, json.loads(record).get("title", "Unknown"))
            for key, record in shared_state.get_db("protected").retrieve_all_titles()
        ]
        return view.challenge(
            provider_type,
            package_id,
            title,
            url_with_quick_transfer_params,
            package.get("original_url"),
            packages,
            sponsors_hint(),
            csrf=browser_action_token(),
        )

    def register_provider(provider):
        @app.get(f"/captcha/{provider}")
        def serve_provider():
            return render_provider(provider)

    for provider in view.PROVIDERS:
        register_provider(provider)

    @app.get("/captcha/custom.user.js")
    @public_endpoint
    def serve_custom_user_js():
        from quasarr.storage.custom_sources import load_definitions

        hosts = [
            str(d.get("hostname") or "")
            for d in load_definitions().values()
            if (d.get("download") or {}).get("userscript") and d.get("hostname")
        ]
        response.content_type = "application/javascript"
        response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
        return custom_user_js(hosts)

    @app.get("/api/captcha/pending")
    @require_api_key
    def pending_captchas():
        response.set_header("Cache-Control", "no-store")
        return {"count": shared_state.get_db("protected").count_keys()}

    def register_userscript(name):
        @app.get(f"/captcha/{name}.user.js")
        @public_endpoint
        def serve_userscript():
            response.content_type = "application/javascript"
            response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
            response.set_header("X-Content-Type-Options", "nosniff")
            metadata = {}
            if fields := SCRIPTS[name]:
                config = shared_state.values["config"]("Hostnames")
                metadata = {key: config.get(key) for key in fields}
            return render_userscript(name, metadata)

    for name in SCRIPTS:
        register_userscript(name)

    def sponsors_hint():
        if shared_state.values.get("helper_active"):
            return ""
        try:
            today, month = StatsHelper(shared_state).manual_captcha_counts()
        except Exception:
            return ""
        if today <= SPONSORS_HINT_DAY and month <= SPONSORS_HINT_MONTH:
            return ""
        minutes = max(1, round(month * SECONDS_PER_MANUAL_CAPTCHA / 60))
        return view.usage_hint(today, month, minutes)

    @app.get("/captcha/quick-transfer")
    def handle_quick_transfer():
        """Handle quick transfer from userscript"""
        import zlib

        try:
            package_id = request.query.get("pkg_id")
            failure_reason = request.query.get("error")
            if package_id and failure_reason:
                check_package_exists(package_id)
                protected_data = json.loads(
                    shared_state.get_db("protected").retrieve(package_id)
                )
                protected_links = protected_data.get("links", [])
                has_hide_links = any(
                    "hide."
                    in (link[0] if isinstance(link, (list, tuple)) else str(link))
                    for link in protected_links
                )
                try:
                    expected_selection = confirm_hide_episode_selection(
                        protected_links, get_hide_episode_confirmation()
                    )
                except HideEpisodeError as e:
                    return render_manual_failure(str(e))
                is_offline = "Package is offline (0 files online)" in failure_reason
                if has_hide_links and expected_selection is None and not is_offline:
                    return render_manual_failure(failure_reason)
                StatsHelper(shared_state).increment_failed_decryptions_manual()
                return mark_manual_package_failed(
                    package_id, protected_data.get("title", "Unknown"), failure_reason
                )
            compressed_links = request.query.get("links", "")

            if not package_id or not compressed_links:
                return view.result("Missing parameters")

            # Decode the compressed links using urlsafe_b64decode
            # Add padding if needed
            padding = 4 - (len(compressed_links) % 4)
            if padding != 4:
                compressed_links += "=" * padding

            try:
                decoded = urlsafe_b64decode(compressed_links)
            except Exception as e:
                info(translate("Base64 decode error: {e}", e=e))
                return view.result("Could not read the submitted links.")

            # Decompress using zlib - use raw deflate format (no header)
            try:
                decompressed = zlib.decompress(
                    decoded, -15
                )  # -15 = raw deflate, no zlib header
            except Exception as e:
                trace(translate("Decompression error: {e}, trying with header...", e=e))
                try:
                    # Fallback: try with zlib header
                    decompressed = zlib.decompress(decoded)
                except Exception as e2:
                    info(
                        translate(
                            "Decompression failed without and with header: {e2}", e2=e2
                        )
                    )
                    return view.result("Could not read the submitted links.")

            links_text = decompressed.decode("utf-8")

            # Parse links and restore protocols
            raw_links = [
                link.strip() for link in links_text.split("\n") if link.strip()
            ]
            links = []
            for link in raw_links:
                if not link.startswith(("http://", "https://")):
                    link = "https://" + link
                links.append(link)

            debug(
                translate(
                    "Quick transfer received <green>{count}</green> links for package <y>{package_id}</y>",
                    count=len(links),
                    package_id=package_id,
                )
            )

            # Get package info
            raw_data = shared_state.get_db("protected").retrieve(package_id)
            if not raw_data:
                return view.result("Package not found")

            data = json.loads(raw_data)
            title = data.get("title", "Unknown")
            password = data.get("archive_password") or data.get("password", "")

            try:
                confirm_hide_episode_selection(
                    data.get("links", []), get_hide_episode_confirmation()
                )
            except HideEpisodeError as e:
                StatsHelper(shared_state).increment_failed_decryptions_manual()
                return mark_manual_package_failed(package_id, title, str(e))

            # Download the package
            submit_result = submit_final_download_urls(
                shared_state,
                links,
                title,
                password,
                package_id,
                remove_protected=True,
                notification_details={"method": "manual"},
            )

            if submit_result["success"]:
                final_links = submit_result["links"]
                StatsHelper(shared_state).increment_package_with_links(final_links)
                StatsHelper(shared_state).increment_captcha_decryptions_manual()

                info(
                    translate(
                        "Quick transfer successful: <g>{count}</g> links processed",
                        count=len(final_links),
                    )
                )

                return render_captcha_success_page(title, len(final_links), package_id)
            else:
                StatsHelper(shared_state).increment_failed_decryptions_manual()
                if submit_result.get("persisted_failure"):
                    return view.result(
                        "Package marked as failed.", submit_result["reason"]
                    )
                return view.result(
                    "Failed to submit package to your downloader.",
                    submit_result.get("reason", ""),
                )

        except HTTPResponse:
            raise
        except Exception as e:
            error(translate("Quick transfer error: {e}", e=e))
            return view.result("Could not collect links")

    app.get("/captcha/delete/<package_id>", callback=confirm_delete)

    @app.post("/captcha/delete/<package_id>")
    @require_browser_action
    def delete_captcha_package(package_id):
        title = request.forms.getunicode("title") or None
        success = delete_package(shared_state, package_id, title)

        return view.result(
            "Package successfully deleted!" if success else "Failed to delete package!",
            success=success,
            clear=package_id if success else "",
            remaining=bool(shared_state.get_db("protected").retrieve_all_titles()),
        )

    @app.post("/captcha/bypass-submit")
    @require_browser_action
    def handle_bypass_submit():
        """Handle manual submission of pasted download links"""
        try:
            package_id = request.forms.get("package_id")
            links_input = request.forms.getunicode("links", "").strip()
            if not package_id:
                return view.result("Missing package information.")

            protected_data = json.loads(check_package_exists(package_id))
            title = protected_data["title"]
            password = (
                protected_data.get("archive_password")
                or protected_data.get("password")
                or ""
            )
            try:
                confirm_hide_episode_selection(protected_data.get("links", []), None)
            except HideEpisodeError as e:
                StatsHelper(shared_state).increment_failed_decryptions_manual()
                return mark_manual_package_failed(package_id, title, str(e))

            # Process links input
            if links_input:
                info(
                    translate("Processing direct links bypass for {title}", title=title)
                )
                raw_links = [
                    link.strip() for link in links_input.split("\n") if link.strip()
                ]
                links = [
                    l
                    for l in raw_links
                    if l.lower().startswith(("http://", "https://"))
                ]

                info(
                    translate(
                        "Received <green>{count}</green> valid direct download links (from <y>{count_2}</y> provided)",
                        count=len(links),
                        count_2=len(raw_links),
                    )
                )
            else:
                return view.result("Please provide the download links.")

            # Download the package
            if links:
                submit_result = submit_final_download_urls(
                    shared_state,
                    links,
                    title,
                    password,
                    package_id,
                    remove_protected=True,
                    notification_details={"method": "manual"},
                )
                if submit_result["success"]:
                    final_links = submit_result["links"]
                    StatsHelper(shared_state).increment_package_with_links(final_links)
                    StatsHelper(shared_state).increment_captcha_decryptions_manual()

                    return render_captcha_success_page(
                        title, len(final_links), package_id
                    )
                else:
                    StatsHelper(shared_state).increment_failed_decryptions_manual()
                    if submit_result.get("persisted_failure"):
                        return view.result(
                            "Package marked as failed.", submit_result["reason"]
                        )
                    return view.result(
                        "Failed to submit package to your downloader.",
                        submit_result.get("reason", ""),
                    )
            else:
                return view.result("No valid links found.")

        except HTTPResponse:
            # a package solved meanwhile, as by a second click, answers with its own page
            raise
        except Exception as e:
            info(translate("Bypass submission error: {e}", e=e))
            return view.result("Could not collect links")
