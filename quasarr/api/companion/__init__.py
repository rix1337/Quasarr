# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import time
from functools import cache, wraps

from bottle import HTTPResponse, abort, request, response

from quasarr.api.config.sponsors import runtime_settings, vip_expiry
from quasarr.constants import PROTECTED_PATTERNS
from quasarr.downloads import fail, submit_final_download_urls
from quasarr.downloads.backends import submission_ready
from quasarr.downloads.linkcrypters.hide import (
    HideEpisodeError,
    confirm_hide_episode_selection,
    hide_links_first,
    is_hide_link,
)
from quasarr.downloads.mirror_filters import link_priority_rank
from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.auth import require_api_key
from quasarr.providers.log import error, info, warn
from quasarr.providers.notifications.helpers.notification_types import NotificationType
from quasarr.providers.notifications.outbox import queue_release_update
from quasarr.providers.statistics import StatsHelper
from quasarr.providers.twocaptcha import remember_account
from quasarr.storage.categories import (
    download_categories_reader,
    get_download_category_from_package_id,
    get_download_category_mirrors,
)
from quasarr.storage.config import Config


def require_helper_active(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if shared_state.values.get("helper_active", False):
            last_seen = shared_state.values.get("helper_last_seen", 0)
            if last_seen > 0 and time.time() - last_seen > 300:
                warn(
                    translate(
                        "Automatic CAPTCHA solving has been inactive for five minutes."
                    )
                )
                shared_state.update("helper_active", False)

        if not shared_state.values.get("helper_active"):
            abort(402, "Sponsors Payment Required")
        return func(*args, **kwargs)

    return wrapper


def normalize_helper_supported_urls(url_patterns):
    if not isinstance(url_patterns, (list, tuple, set)):
        return []

    normalized_patterns = []
    seen_patterns = set()

    for pattern in url_patterns:
        if pattern is None:
            continue

        normalized_pattern = str(pattern).strip().lower()
        if not normalized_pattern or normalized_pattern in seen_patterns:
            continue

        normalized_patterns.append(normalized_pattern)
        seen_patterns.add(normalized_pattern)

    return normalized_patterns


def normalize_helper_supported_mirrors(mirrors):
    return normalize_helper_supported_urls(mirrors)


def extract_helper_candidate_url(link):
    if isinstance(link, (list, tuple)) and link:
        candidate = link[0]
    else:
        candidate = link

    if not isinstance(candidate, str):
        return ""

    return candidate.strip()


def extract_helper_candidate_mirror(link):
    if isinstance(link, (list, tuple)) and len(link) > 1 and isinstance(link[1], str):
        return link[1].strip().lower()
    return ""


def is_rapidgator_link(link):
    if isinstance(link, (list, tuple)) and len(link) > 1:
        mirror_name = link[1]
        if isinstance(mirror_name, str) and "rapidgator" in mirror_name.lower():
            return True

    return "rapidgator" in extract_helper_candidate_url(link).lower()


def prioritize_helper_supported_links(
    links, supported_url_patterns, supported_mirrors=None
):
    if not isinstance(links, list):
        return [], []

    normalized_patterns = normalize_helper_supported_urls(supported_url_patterns)
    normalized_mirrors = normalize_helper_supported_mirrors(supported_mirrors)
    if not normalized_patterns and not normalized_mirrors:
        return list(links), list(links)

    supported_links = []
    unsupported_links = []

    for link in links:
        candidate_url = extract_helper_candidate_url(link).lower()
        if (
            candidate_url
            and any(pattern in candidate_url for pattern in normalized_patterns)
        ) or extract_helper_candidate_mirror(link) in normalized_mirrors:
            supported_links.append(link)
        else:
            unsupported_links.append(link)

    return supported_links + unsupported_links, supported_links


def select_helper_package(
    protected_packages, supported_url_patterns, supported_mirrors=None
):
    read_categories = download_categories_reader()
    read_mirrors = cache(get_download_category_mirrors)
    for package in protected_packages:
        data = json.loads(package[1])
        if "disabled" in data:
            continue

        raw_links = data.get("links")
        if not isinstance(raw_links, list) or not raw_links:
            continue
        # Order links by the category's mirror-whitelist: the whitelist order is
        # the priority ranking. Without an explicit whitelist, fall back to the
        # legacy rapidgator-first default.
        mirror_priority = []
        try:
            category = get_download_category_from_package_id(
                package[0], read_categories
            )
            mirror_priority = read_mirrors(category, lowercase=True)
        except Exception:
            mirror_priority = []

        if mirror_priority:
            prioritized_links = sorted(
                raw_links, key=lambda link: link_priority_rank(link, mirror_priority)
            )
        else:
            rapid = [ln for ln in raw_links if is_rapidgator_link(ln)]
            others = [ln for ln in raw_links if not is_rapidgator_link(ln)]
            prioritized_links = rapid + others

        prioritized_links = hide_links_first(prioritized_links)
        prioritized_links, supported_links = prioritize_helper_supported_links(
            prioritized_links,
            supported_url_patterns,
            supported_mirrors,
        )
        if (supported_url_patterns or supported_mirrors) and not supported_links:
            continue

        return package[0], data, prioritized_links

    return None


def setup_companion_routes(app, *, private=False, local_ipc=False):
    active_revision = None

    if private:

        @app.get("/sponsors_helper/api/runtime/")
        def runtime_api():
            if not local_ipc:
                response.set_header("Cache-Control", "no-store")
            return runtime_settings()

    def authorize(handler):
        if not private:
            return require_api_key(handler)

        @wraps(handler)
        def local(*args, **kwargs):
            revision = (
                kwargs.pop("revision", None)
                if local_ipc
                else request.headers.get("X-Helper-Revision")
            )
            if handler.__name__ != "ping_api":
                settings = runtime_settings()
                if not settings["github_token"] or revision != settings["revision"]:
                    abort(402, "Authorization required")
                if handler.__name__ != "set_sponsor_status_api":
                    if revision != active_revision:
                        abort(402, "Entitlement required")
                    expiry = vip_expiry(shared_state.values.get("helper_entitlement"))
                    if expiry and expiry.timestamp() <= time.time():
                        abort(402, "VIP access expired")
            if handler.__name__ == "set_sponsor_status_api":
                kwargs["revision"] = revision
            return handler(*args, **kwargs)

        return local

    def get_protected_release(package_id):
        try:
            raw_data = shared_state.get_db("protected").retrieve(package_id)
            data = json.loads(raw_data) if raw_data else None
        except Exception as e:
            info(
                translate(
                    'Error reading protected package "{package_id}" for notification: {e}',
                    package_id=package_id,
                    e=e,
                )
            )
            return None
        return data if isinstance(data, dict) else None

    def extract_failure_reason(data, default_reason=None):
        if not isinstance(data, dict):
            return default_reason

        reason = data.get("reason") or data.get("error")
        if reason:
            return str(reason)
        return default_reason

    def mark_helper_package_failed(package_id, title, reason, manual_fallback=False):
        protected_release = get_protected_release(package_id)
        if protected_release is None:
            # The package was solved, failed or removed while the helper was
            # working on it. Do not revive it as a second failure.
            return abort(404, "Protected package not found")
        StatsHelper(shared_state).increment_failed_decryptions_automatic()
        if manual_fallback:
            manual_result = require_manual_solution(
                package_id, protected_release, reason, exhausted=True
            )
            if manual_result:
                return manual_result
        if protected_release and protected_release.get("title"):
            title = protected_release["title"]
        fail(title, package_id, shared_state, reason=reason)
        try:
            shared_state.get_db("protected").delete(package_id)
        except Exception as e:
            info(
                translate(
                    'Error deleting protected package "{package_id}" after helper failure: {e}',
                    package_id=package_id,
                    e=e,
                )
            )
        queue_release_update(
            shared_state,
            protected_release or {"title": title},
            NotificationType.FAILED,
            package_id,
            details={"reason": reason},
        )
        return {
            "success": False,
            "failed": True,
            "reason": reason,
        }

    def disable_protected_release(package_id):
        """Stop automatic attempts. False if the package was removed meanwhile."""

        def change(raw):
            data = json.loads(raw)
            data["disabled"] = True
            return json.dumps(data)

        return shared_state.get_db("protected").update_existing(package_id, change)

    def require_manual_solution(package_id, protected_release, reason, exhausted=False):
        links = (protected_release or {}).get("links", [])
        # Hide reports whether a failure is final, so only exhausted attempts count.
        if not any(
            PROTECTED_PATTERNS["filecrypt"].search(extract_helper_candidate_url(link))
            or (exhausted and is_hide_link(link))
            for link in links
        ):
            return None

        # Offline packages cannot be resolved manually; let the failure persist
        if "offline" in str(reason).lower():
            return None

        # Solver exhaustion does not establish that the container is unavailable.
        # Keep its links for the browser, but stop automatic helper retries.
        if not disable_protected_release(package_id):
            return abort(404, "Protected package not found")
        info(
            translate(
                "Manual CAPTCHA solution required for <y>{title}</y>: {reason}",
                title=protected_release.get("title", "Unknown"),
                reason=reason,
            )
        )
        queue_release_update(
            shared_state,
            protected_release,
            NotificationType.DISABLED,
            package_id,
            details={"reason": reason},
        )
        return {
            "success": False,
            "failed": False,
            "manual_required": True,
            "reason": reason,
        }

    @app.get("/sponsors_helper/api/ping/")
    @authorize
    def ping_api():
        """Health check endpoint for SponsorsHelper to verify connectivity."""
        return "pong"

    @app.get("/sponsors_helper/api/credentials/<hostname>/")
    @authorize
    @require_helper_active
    def credentials_api(hostname):
        section = hostname.upper()
        if section not in ["AL", "BX", "DD", "DL", "NX", "JUNKIES"]:
            return abort(404, f"No credentials for {hostname}")

        config = Config(section)
        user = config.get("user")
        password = config.get("password")

        if not user or not password:
            return abort(404, f"Credentials not set for {hostname}")

        return {"user": user, "pass": password}

    @app.get("/sponsors_helper/api/mirrors/<package_id>/")
    @authorize
    @require_helper_active
    def mirrors_api(package_id):
        category = get_download_category_from_package_id(package_id)
        mirrors = get_download_category_mirrors(category)
        return {"mirrors": mirrors}

    @app.post("/sponsors_helper/api/to_decrypt/")
    @authorize
    def to_decrypt_api(payload=None):
        shared_state.update("helper_active", True)
        shared_state.update("helper_last_seen", int(time.time()))
        try:
            protected = shared_state.get_db("protected").retrieve_all_titles()
            if not protected:
                return abort(404, "No encrypted packages found")

            payload = payload if local_ipc else request.json
            if not isinstance(payload, dict) or "supported_urls" not in payload:
                return abort(400, "Missing supported_urls")

            supported_url_patterns = normalize_helper_supported_urls(
                payload["supported_urls"]
            )
            if not supported_url_patterns:
                return abort(400, "Missing supported_urls")
            supported_mirrors = normalize_helper_supported_mirrors(
                payload.get("supported_mirrors")
            )

            # Issue #350: only hand SponsorsHelper packages where at least one URL
            # matches the helper's advertised support, and move that URL to the front.
            selected_package = select_helper_package(
                protected, supported_url_patterns, supported_mirrors
            )

            if not selected_package:
                return abort(404, "No valid packages found")

            # Links solved now could not be delivered, so the CAPTCHA would be wasted.
            if not submission_ready(shared_state):
                return abort(503, "Downloader is not available")

            package_id, data, prioritized_links = selected_package
            title = data["title"]
            mirror = data.get("mirror")
            if mirror in (None, "None") and prioritized_links:
                first_link = prioritized_links[0]
                if isinstance(first_link, (list, tuple)) and len(first_link) > 1:
                    mirror = first_link[1]
            mirror = None if mirror == "None" else mirror
            password = data["password"]

            to_decrypt = {
                "name": title,
                "id": package_id,
                "url": prioritized_links,
                "mirror": mirror,
                "password": password,
                "max_attempts": 3,
                "source": data.get("source"),
            }
            if data.get("source_data"):
                to_decrypt["source_data"] = data["source_data"]
            return {"to_decrypt": to_decrypt}
        except HTTPResponse:
            raise
        except Exception as e:
            return abort(500, str(e))

    @app.post("/sponsors_helper/api/download/")
    @authorize
    @require_helper_active
    def download_api(payload=None):
        try:
            data = (payload if local_ipc else request.json) or {}
            if not isinstance(data, dict):
                return abort(400, "Missing or invalid JSON object")
            title = data.get("name")
            package_id = data.get("package_id")
            download_links = data.get("urls")
            password = data.get("password")
            notification = data.get("notification")
            episode_selection = data.get("episode_selection")

            if not isinstance(notification, dict):
                return abort(400, "Missing or invalid 'notification' object")
            if not isinstance(notification.get("solvers"), list):
                return abort(400, "Missing or invalid 'notification.solvers' list")
            if not package_id:
                return abort(400, "Missing or invalid 'package_id'")
            if not title:
                title = "Unknown"
            if not isinstance(download_links, list):
                return mark_helper_package_failed(
                    package_id,
                    title,
                    "Automatic CAPTCHA solving returned an invalid download payload.",
                    manual_fallback=True,
                )

            if download_links:
                protected_release = get_protected_release(package_id)
                if (
                    not isinstance(protected_release, dict)
                    or not isinstance(protected_release.get("links"), list)
                    or not protected_release["links"]
                ):
                    return abort(404, "Protected package not found")
                try:
                    confirm_hide_episode_selection(
                        protected_release["links"],
                        episode_selection,
                    )
                except HideEpisodeError as e:
                    return mark_helper_package_failed(package_id, title, str(e))

            info(
                translate(
                    "Received <green>{count}</green> download links for <y>{title}</y>",
                    count=len(download_links),
                    title=title,
                )
            )

            if download_links:
                submit_result = submit_final_download_urls(
                    shared_state,
                    download_links,
                    title,
                    protected_release.get("archive_password") or password,
                    package_id,
                    remove_protected=True,
                    notification_details=notification,
                )
                if submit_result["success"]:
                    final_links = submit_result["links"]
                    StatsHelper(shared_state).increment_package_with_links(final_links)
                    StatsHelper(shared_state).increment_captcha_decryptions_automatic()

                    log_msg = translate(
                        "Download successfully started for <y>{title}</y>", title=title
                    )
                    providers = notification.get("solvers")
                    used_providers = []
                    if isinstance(providers, list) and providers:
                        for provider in providers:
                            if not isinstance(provider, dict):
                                continue
                            provider_name = provider.get("name")
                            if provider_name:
                                used_providers.append(str(provider_name))
                    if used_providers:
                        unique_providers = sorted(set(used_providers))
                        log_msg += translate(
                            " | Providers: {unique_providers}",
                            unique_providers=", ".join(unique_providers),
                        )
                    if notification.get("duration_seconds") is not None:
                        log_msg += translate(
                            " | Duration: {duration_seconds}s",
                            duration_seconds=notification.get("duration_seconds"),
                        )
                    info(log_msg)
                    return f"Downloaded {len(final_links)} download links for {title}"
                elif submit_result.get("persisted_failure"):
                    StatsHelper(shared_state).increment_failed_decryptions_automatic()
                    return {
                        "success": False,
                        "failed": True,
                        "reason": submit_result["reason"],
                    }
                else:
                    info(translate("Download failed for <y>{title}</y>", title=title))
            else:
                return mark_helper_package_failed(
                    package_id,
                    title,
                    "Automatic CAPTCHA solving returned no download links.",
                    manual_fallback=True,
                )

        except HTTPResponse:
            raise
        except Exception as e:
            info(translate("Error decrypting: {e}", e=e))

        StatsHelper(shared_state).increment_failed_decryptions_automatic()
        return abort(500, "Failed")

    @app.post("/sponsors_helper/api/disable/")
    @authorize
    @require_helper_active
    def disable_api(payload=None):
        try:
            data = (payload if local_ipc else request.json) or {}
            if not isinstance(data, dict):
                return {"error": "Missing or invalid JSON object"}, 400
            package_id = data.get("package_id")
            reason = extract_failure_reason(data)

            if not package_id:
                return {"error": "Missing package_id"}, 400

            blob = shared_state.get_db("protected").retrieve(package_id)
            if not blob:
                # A stale disable callback must not revive a package that was
                # already solved, failed or removed.
                return {"error": "Protected package not found"}, 404

            package_data = json.loads(blob)
            title = package_data.get("title")
            if not disable_protected_release(package_id):
                return {"error": "Protected package not found"}, 404
            StatsHelper(shared_state).increment_failed_decryptions_automatic()
            if reason:
                # The solver's own output is discarded, so this is its only log entry.
                info(
                    translate(
                        "Manual CAPTCHA solution required for <y>{title}</y>: {reason}",
                        title=title,
                        reason=reason,
                    )
                )
            else:
                info(translate("Disabled package {title}", title=title))

            StatsHelper(shared_state).increment_captcha_decryptions_automatic()

            queue_release_update(
                shared_state,
                package_data,
                NotificationType.DISABLED,
                package_id,
                details={"reason": reason} if reason else None,
            )

            return f"Package <y>{title}</y> disabled"

        except Exception as e:
            info(translate("Error handling disable: {e}", e=e))
            return {"error": str(e)}, 500

    @app.delete("/sponsors_helper/api/fail/")
    @authorize
    @require_helper_active
    def fail_api(payload=None):
        try:
            data = (payload if local_ipc else request.json) or {}
            package_id = data.get("package_id")
            # SponsorsHelper might send 'name' or 'title'
            title = data.get("name") or data.get("title")
            reason = extract_failure_reason(
                data,
                default_reason="Too many failed attempts by SponsorsHelper",
            )

            # 1. Try to find package in Protected DB if ID is missing but Title exists
            if not package_id and title:
                try:
                    protected_packages = shared_state.get_db(
                        "protected"
                    ).retrieve_all_titles()
                    for pkg in protected_packages:
                        # pkg is (id, json_str)
                        try:
                            pkg_data = json.loads(pkg[1])
                            if pkg_data.get("title") == title:
                                package_id = pkg[0]
                                info(
                                    translate(
                                        "Found package ID <y>{package_id}</y> for title <y>{title}</y>",
                                        package_id=package_id,
                                        title=title,
                                    )
                                )
                                break
                        except Exception:
                            pass
                except Exception as e:
                    info(translate("Error searching protected DB by title: {e}", e=e))

            # 2. If we have an ID, try to get canonical title from DB (if not provided or to verify)
            protected_release = None
            if package_id:
                protected_release = get_protected_release(package_id)
                if protected_release is None:
                    # A late helper callback must not recreate a package that was
                    # already solved, failed or deleted by another flow.
                    return abort(404, "Protected package not found")
                StatsHelper(shared_state).increment_failed_decryptions_automatic()
                manual_result = require_manual_solution(
                    package_id,
                    protected_release,
                    reason,
                    exhausted=data.get("exhausted") is True,
                )
                if manual_result:
                    return manual_result
                if protected_release.get("title"):
                    title = protected_release["title"]

            if not title:
                title = "Unknown"

            if package_id:
                info(
                    translate(
                        "Marking package <y>{title}</y> with ID <y>{package_id}</y> as failed",
                        title=title,
                        package_id=package_id,
                    )
                )
                failed = fail(
                    title,
                    package_id,
                    shared_state,
                    reason=reason,
                )

                # Always try to delete from protected, even if fail() returns False
                try:
                    shared_state.get_db("protected").delete(package_id)
                except Exception as e:
                    info(translate("Error deleting from protected DB: {e}", e=e))

                # Verify deletion
                try:
                    if shared_state.get_db("protected").retrieve(package_id):
                        info(
                            translate(
                                "Verification failed: Package {package_id} still exists in protected DB",
                                package_id=package_id,
                            )
                        )
                except Exception:
                    pass

                if failed:
                    queue_release_update(
                        shared_state,
                        protected_release or {"title": title},
                        NotificationType.FAILED,
                        package_id,
                        details={"reason": reason},
                    )
                    return f'Package <y>{title}</y> with ID <y>{package_id}</y> marked as failed!"'
                else:
                    return f"Package <y>{title}</y> processed."
            else:
                return abort(400, "Missing package_id")
        except HTTPResponse:
            raise
        except Exception as e:
            info(translate("Error moving to failed: {e}", e=e))

        return abort(500, "Failed")

    @app.put("/sponsors_helper/api/solver_status/")
    @authorize
    def solver_status_api(payload=None, revision=None):
        try:
            if not local_ipc:
                payload = json.loads(request.body.read().decode("utf-8"))
            if not isinstance(payload, dict):
                abort(400, "Invalid solver status")
            state = str(payload.get("state") or "unknown")
            balance = payload.get("balance")
            if state not in {"ok", "low", "empty", "invalid", "missing", "unknown"}:
                abort(400, "Invalid solver status")
            config = Config("SponsorsHelper")
            remember_account(config.get("twocaptcha") or "", state, balance)
            if state == "missing":
                warn(
                    translate(
                        "Automatic CAPTCHA solving is active, but no 2Captcha API key is configured."
                    )
                )
            elif state == "invalid":
                error(translate("2Captcha rejected the configured API key."))
            elif state == "empty":
                error(
                    translate(
                        "2Captcha balance is 0. Automatic CAPTCHA solving is blocked."
                    )
                )
            elif state == "low":
                warn(
                    translate(
                        "2Captcha balance is low ({balance}). Top it up before solving stops.",
                        balance=balance,
                    )
                )
            return "ok"
        except HTTPResponse:
            raise
        except Exception as exc:
            abort(500, str(exc))

    @app.put("/sponsors_helper/api/set_sponsor_status/")
    @authorize
    def set_sponsor_status_api(payload=None, revision=None):
        nonlocal active_revision
        try:
            if not local_ipc:
                payload = json.loads(request.body.read().decode("utf-8"))
            activate = payload["activate"]
            entitlement = payload.get("entitlement") if private else None
            expiry = vip_expiry(entitlement)
            if (
                private
                and isinstance(entitlement, dict)
                and entitlement.get("kind") == "vip_guest"
            ):
                if expiry is None:
                    abort(400, "Invalid VIP expiration")
                activate = bool(activate and expiry.timestamp() > time.time())
                if not activate:
                    active_revision = None
                    shared_state.update("helper_entitlement", entitlement)
                    shared_state.update("helper_active", False)
                    return "VIP access expired."
            if activate:
                if private:
                    if revision != active_revision:
                        shared_state.update("helper_entitlement", {})
                    active_revision = revision
                    if isinstance(entitlement, dict):
                        shared_state.update("helper_entitlement", entitlement)
                shared_state.update("helper_active", True)
                shared_state.update("helper_last_seen", int(time.time()))
                info(translate("Sponsor status activated successfully"))
                return "Sponsor status activated successfully!"
        except HTTPResponse:
            raise
        except (KeyError, TypeError, ValueError):
            pass
        return abort(500, "Failed")
