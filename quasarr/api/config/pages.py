# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337


from bottle import response

from quasarr.api.jdownloader import get_jdownloader_status
from quasarr.providers import shared_state
from quasarr.providers.auth import (
    show_logout_link,
)
from quasarr.providers.hostname_issues import get_all_hostname_issues
from quasarr.providers.utils import (
    get_search_capability_category,
    has_source_capability_for_category,
)
from quasarr.search.sources import get_sources
from quasarr.search.sources.helpers import (
    get_hostnames,
    get_login_required_hostnames,
    get_radarr_required_hostnames,
    get_sonarr_required_hostnames,
)
from quasarr.storage.categories import (
    get_download_categories,
    get_download_category_mirrors,
    get_search_categories,
    get_search_category_sources,
    get_search_category_whitelist_owner,
)
from quasarr.storage.config import Config
from quasarr.storage.custom_sources import get_custom_sources
from quasarr.storage.setup.arr import missing_arr_client_requirement
from quasarr.storage.setup.radarr import is_radarr_configured
from quasarr.storage.setup.sonarr import is_sonarr_configured
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.categories import render_categories
from quasarr.web.overview import render_overview


def overview():
    pending = shared_state.get_db("protected").count_keys()
    api_key = Config("API").get("key")

    jd_status = get_jdownloader_status(shared_state)

    # Get JDownloader config for the inline form
    jd_config = Config("JDownloader")
    jd_user = jd_config.get("user") or ""
    jd_pass = jd_config.get("password") or ""
    jd_device = jd_config.get("device") or ""

    # Calculate hostname status
    hostnames_config = Config("Hostnames")
    skip_login_db = DataBase("skip_login")
    hostname_issues = get_all_hostname_issues()

    working_count = 0
    total_count = 0

    radarr_required = set(get_radarr_required_hostnames())
    radarr_ok = is_radarr_configured(shared_state)
    sonarr_required = set(get_sonarr_required_hostnames())
    sonarr_ok = is_sonarr_configured(shared_state)

    login_required = set(get_login_required_hostnames())
    for site_key in shared_state.values["sites"]:
        shorthand = site_key.lower()
        current_value = hostnames_config.get(shorthand)

        # Skip unset hostnames and skipped logins
        if not current_value:
            continue
        if shorthand in login_required:
            skip_val = skip_login_db.retrieve(shorthand)
            if skip_val and str(skip_val).lower() == "true":
                continue
        # This hostname counts toward total
        total_count += 1

        # Check if it's working (no issues and dependencies met)
        if shorthand in hostname_issues:
            continue
        if missing_arr_client_requirement(
            shorthand, radarr_required, sonarr_required, radarr_ok, sonarr_ok
        ):
            continue
        working_count += 1

    for custom_key in get_custom_sources():
        total_count += 1
        if custom_key not in hostname_issues:
            working_count += 1

    # FlareSolverr status
    skip_flaresolverr_db = DataBase("skip_flaresolverr")
    is_flaresolverr_skipped = skip_flaresolverr_db.retrieve("skipped")
    flaresolverr_url = Config("FlareSolverr").get("url") or ""

    # Radarr settings
    radarr_config = Config("Radarr")
    radarr_url = radarr_config.get("url") or ""
    radarr_api_key = radarr_config.get("api_key") or ""

    # Sonarr settings
    sonarr_config = Config("Sonarr")
    sonarr_url = sonarr_config.get("url") or ""
    sonarr_api_key = sonarr_config.get("api_key") or ""

    return render_overview(
        pending=pending,
        api_key=api_key,
        jd_status=jd_status,
        jd_user=jd_user,
        jd_pass=jd_pass,
        jd_device=jd_device,
        working_count=working_count,
        total_count=total_count,
        is_flaresolverr_skipped=is_flaresolverr_skipped,
        flaresolverr_url=flaresolverr_url,
        radarr_url=radarr_url,
        radarr_api_key=radarr_api_key,
        sonarr_url=sonarr_url,
        sonarr_api_key=sonarr_api_key,
        notification_settings=shared_state.values.get("notification_settings", {}),
        timeout_slow_mode_settings=shared_state.values.get("timeout_slow_mode", {}),
        crypters_enabled=shared_state.values.get("crypters_enabled") or {},
        internal_address=shared_state.values["internal_address"],
        logout=show_logout_link(),
    )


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
