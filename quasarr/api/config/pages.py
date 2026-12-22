# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from bottle import redirect, response

from quasarr.api.jdownloader import get_jdownloader_status
from quasarr.downloads.backends.config import haul_config, pyload_config
from quasarr.providers import shared_state
from quasarr.providers.auth import (
    show_logout_link,
)
from quasarr.providers.utils import (
    get_search_capability_category,
    has_source_capability_for_category,
)
from quasarr.providers.version import get_version
from quasarr.search.sources import get_sources
from quasarr.search.sources.helpers import (
    get_hostnames,
)
from quasarr.storage.categories import (
    get_download_categories,
    get_download_category_mirrors,
    get_search_categories,
    get_search_category_sources,
    get_search_category_whitelist_owner,
)
from quasarr.storage.config import Config
from quasarr.storage.setup.downloader import downloader_status
from quasarr.storage.setup.sites import site_issue_count, sites_overview
from quasarr.web.categories import render_categories
from quasarr.web.overview import render_overview
from quasarr.web.settings import (
    SLUGS,
    render_settings,
    render_settings_page,
    settings_status,
)


def settings_context():
    """Everything the settings pages and their status lines are built from."""
    from quasarr.storage.setup.radarr import is_radarr_configured
    from quasarr.storage.setup.sonarr import is_sonarr_configured

    jd_config = Config("JDownloader", create=False)
    haul = haul_config(shared_state)
    pyload = pyload_config(shared_state)
    sites = sites_overview(shared_state)["sites"]
    radarr_config = Config("Radarr")
    sonarr_config = Config("Sonarr")
    notification_settings = shared_state.values.get("notification_settings", {})
    timeout_settings = shared_state.values.get("timeout_slow_mode", {})
    return {
        "api_key": Config("API").get("key"),
        "internal_address": shared_state.values["internal_address"],
        "downloader_status": downloader_status(shared_state),
        "haul_url": haul.get("url", ""),
        "haul_import_root": haul.get("import_root", ""),
        "pyload_url": pyload.get("url", ""),
        "pyload_import_root": pyload.get("import_root", ""),
        "jd_status": get_jdownloader_status(shared_state),
        "jd_user": jd_config.get("user") or "",
        "jd_pass": jd_config.get("password") or "",
        "jd_device": jd_config.get("device") or "",
        # The dashboard needs only counts and the names affected by each setting.
        "requirements": [
            {"key": site["key"], "name": site["name"], "missing": site["missing"]}
            for site in sites
            if site["missing"]
        ],
        "sites": sites,
        # the sites that work through a service, set up or not: it cannot go while they are added
        "dependents": [
            {"key": site["key"], "name": site["name"], "requires": site["requires"]}
            for site in sites
            if site.get("requires")
        ],
        "radarr_url": radarr_config.get("url") or "",
        "radarr_api_key": radarr_config.get("api_key") or "",
        "radarr_ok": is_radarr_configured(shared_state),
        "sonarr_url": sonarr_config.get("url") or "",
        "sonarr_api_key": sonarr_config.get("api_key") or "",
        "sonarr_ok": is_sonarr_configured(shared_state),
        "notification_settings": (
            notification_settings if isinstance(notification_settings, dict) else {}
        ),
        "timeout_slow_mode_settings": (
            timeout_settings if isinstance(timeout_settings, dict) else {}
        ),
        "crypters_enabled": shared_state.values.get("crypters_enabled") or {},
    }


def overview():
    ctx = settings_context()
    sites = ctx.pop("sites")
    latest = shared_state.values.get("last_checked_version")
    current = get_version()
    ctx.update(
        working_count=sum(site["state"] == "ok" for site in sites),
        total_count=len(sites),
        issue_count=site_issue_count(sites),
        broken_count=sum(site["state"] == "error" for site in sites),
        version=current,
        update_version=latest if latest and latest != f"v.{current}" else None,
        started_at=shared_state.values.get("started_at"),
    )
    return render_overview(
        ctx=ctx,
        pending=shared_state.get_db("protected").count_keys(),
        logout=show_logout_link(),
    )


def settings_ui():
    return render_settings(settings_context())


def settings_section(slug):
    if slug == "jdownloader":
        # Saved links from before the page covered both downloaders.
        redirect("/settings/downloader")
    if slug not in SLUGS:
        redirect("/settings")
    ctx = settings_context()
    # the key just made is shown once, unmasked: the flag was set by the regeneration and
    # the first page that shows the key uses it up
    ctx["new_key"] = slug == "arr-connection" and bool(
        shared_state.values.pop("fresh_api_key", False)
    )
    return render_settings_page(slug, ctx)


def settings_status_api():
    response.content_type = "application/json"
    return {"success": True, "status": settings_status(settings_context())}


def categories_ui():
    response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
    response.set_header("Pragma", "no-cache")
    response.set_header("Expires", "0")

    categories = get_download_categories()
    # Prepare hosters list for JS
    supported_categories_per_source = {
        source.initials: source.supported_categories
        for source in get_sources().values()
    }

    all_search_categories = get_search_categories()
    # Sort by ID
    sorted_search_cats = sorted(all_search_categories.items(), key=lambda x: int(x[0]))

    supported_categories_union = set()
    for supported in supported_categories_per_source.values():
        supported_categories_union.update(supported)

    # filter search categories so that any categories without any supporting sources are removed
    sorted_search_cats = [
        (cat_id, details)
        for cat_id, details in sorted_search_cats
        if has_source_capability_for_category(cat_id, supported_categories_union)
    ]

    default_search_cats = []
    custom_search_cats = []
    grouped_default_subcategories = {}

    for cat_id, details in sorted_search_cats:
        cat_id = int(cat_id)
        if cat_id >= 100000:
            custom_search_cats.append((cat_id, details))
            continue

        owner_cat_id = get_search_category_whitelist_owner(cat_id)
        if owner_cat_id != cat_id:
            grouped_default_subcategories.setdefault(owner_cat_id, []).append(
                (cat_id, details)
            )
            continue

        default_search_cats.append((cat_id, details))

    visible_ids = [key for key, _ in default_search_cats + custom_search_cats]
    return render_categories(
        categories=categories,
        mirrors_by_category={
            name: get_download_category_mirrors(name) for name in categories
        },
        default_search_cats=default_search_cats,
        custom_search_cats=custom_search_cats,
        grouped_default_subcategories=grouped_default_subcategories,
        sorted_search_cats=sorted_search_cats,
        sources_by_category={
            key: get_search_category_sources(key) for key in visible_ids
        },
        capabilities={
            key: get_search_capability_category(key) or key for key in visible_ids
        },
        supported_categories_per_source=supported_categories_per_source,
        hostnames=get_hostnames(),
    )
