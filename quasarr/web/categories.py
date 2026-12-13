# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
import json
from html import escape

from bottle import response

from quasarr.constants import (
    DOWNLOAD_CATEGORIES,
    RECOMMENDED_HOSTERS,
    SHARE_HOSTERS,
)
from quasarr.providers.html_templates import json_for_script, render_button, render_form
from quasarr.providers.utils import (
    get_search_capability_category,
    has_source_capability_for_category,
)
from quasarr.search.sources import get_sources
from quasarr.search.sources.helpers import get_hostnames
from quasarr.storage.categories import (
    get_download_categories,
    get_download_category_mirrors,
    get_search_categories,
    get_search_category_sources,
    get_search_category_ui_heading,
    get_search_category_whitelist_owner,
)


def categories_ui():
    """Web UI page for managing categories."""
    response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
    response.set_header("Pragma", "no-cache")
    response.set_header("Expires", "0")

    categories = get_download_categories()
    default_download_categories = [
        cat for cat in DOWNLOAD_CATEGORIES if cat in categories
    ]
    custom_download_categories = sorted(
        [cat for cat in categories if cat not in DOWNLOAD_CATEGORIES]
    )
    ordered_download_categories = (
        default_download_categories + custom_download_categories
    )
    can_add_download_category = len(custom_download_categories) < 10

    # Generate list items for Download Categories
    download_list_items = ""
    for cat in ordered_download_categories:
        emoji = (
            DOWNLOAD_CATEGORIES[cat]["emoji"] if cat in DOWNLOAD_CATEGORIES else "📁"
        )
        mirrors = get_download_category_mirrors(cat)
        mirrors_str = ", ".join(mirrors) if mirrors else "All"
        download_data = escape(json.dumps([cat, mirrors]))
        item_css_class = (
            "category-item custom-category-item"
            if cat not in DOWNLOAD_CATEGORIES
            else "category-item"
        )

        delete_btn = ""
        # Prevent deleting default categories
        if cat not in DOWNLOAD_CATEGORIES:
            delete_btn = f"""
            <button class="btn-danger" data-category-action="deleteCategory" data-args="{escape(json.dumps([str(cat)]))}">Delete</button>
            """

        # Combined edit button
        edit_btn = f"""
        <button class="btn-primary" data-category-action="editCategory" data-args="{download_data}">Edit</button>
        """

        download_list_items += f"""
        <div class="{item_css_class}">
            <span class="category-emoji">{emoji}</span>
            <div class="category-details">
                <span class="category-name">{escape(str(cat))}</span>
                <span class="category-mirrors">Mirrors: {escape(str(mirrors_str))}</span>
            </div>
            <div class="category-actions">
                {delete_btn}
                {edit_btn}
            </div>
        </div>
        """

    # Generate list items for Search Categories
    search_list_items = ""
    all_search_categories = get_search_categories()
    # Sort by ID
    sorted_search_cats = sorted(all_search_categories.items(), key=lambda x: int(x[0]))

    supported_categories_union = set()
    for source in get_sources().values():
        supported_categories_union.update(source.supported_categories)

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

    default_search_cats.sort(key=lambda x: int(x[0]))
    custom_search_cats.sort(key=lambda x: int(x[0]))
    for owner_cat_id in grouped_default_subcategories:
        grouped_default_subcategories[owner_cat_id].sort(key=lambda x: int(x[0]))

    used_custom_base_types = set()
    for custom_cat_id, custom_details in custom_search_cats:
        custom_base_type = custom_details.get("base_type")
        try:
            used_custom_base_types.add(int(custom_base_type))
        except (TypeError, ValueError):
            if int(custom_cat_id) >= 100000:
                used_custom_base_types.add(int(custom_cat_id) - 100000)

    selectable_base_categories = [
        (int(cat_id), details)
        for cat_id, details in sorted_search_cats
        if int(cat_id) < 100000 and int(cat_id) not in used_custom_base_types
    ]
    base_category_options = "".join(
        [
            f'<option value="{int(cat_id)}">{details["name"]} ({int(cat_id)})</option>'
            for cat_id, details in selectable_base_categories
        ]
    )
    can_add_search_category = len(custom_search_cats) < 10 and bool(
        selectable_base_categories
    )

    for cat_id, details in default_search_cats:
        name = details["name"]
        heading_name = get_search_category_ui_heading(name)
        emoji = details["emoji"]
        search_sources = get_search_category_sources(cat_id)
        base_source_category_id = get_search_capability_category(cat_id) or cat_id
        search_sources_str = (
            ", ".join([s.upper() for s in search_sources]) if search_sources else "All"
        )
        search_data = escape(
            json.dumps([cat_id, name, search_sources, base_source_category_id])
        )

        edit_btn = f"""
        <button class="btn-primary" data-category-action="editSearchCategory" data-args="{search_data}">Edit</button>
        """

        inherited_subcats = grouped_default_subcategories.get(cat_id, [])
        category_pills = [f"{name} ({cat_id})"] + [
            f"{sub_details['name']} ({sub_cat_id})"
            for sub_cat_id, sub_details in inherited_subcats
        ]
        category_pills_html = "".join(
            [
                f'<span class="category-badge">{escape(str(pill))}</span>'
                for pill in category_pills
            ]
        )

        search_list_items += f"""
        <div class="category-item">
            <span class="category-emoji">{emoji}</span>
            <div class="category-details">
                <span class="category-name">{escape(str(heading_name))}</span>
                <span class="category-mirrors">Hostnames: {escape(str(search_sources_str))}</span>
                <div class="category-subcategories">
                    {category_pills_html}
                </div>
            </div>
            <div class="category-actions">
                {edit_btn}
            </div>
        </div>
        """

    for cat_id, details in custom_search_cats:
        cat_id = int(cat_id)
        name = details["name"]
        emoji = details["emoji"]
        search_sources = get_search_category_sources(cat_id)
        base_source_category_id = get_search_capability_category(cat_id) or cat_id
        search_sources_str = (
            ", ".join([s.upper() for s in search_sources]) if search_sources else "All"
        )
        search_data = escape(
            json.dumps([cat_id, name, search_sources, base_source_category_id])
        )

        delete_btn = f"""
        <button class="btn-danger" data-category-action="deleteSearchCategory" data-args="{escape(json.dumps([str(cat_id)]))}">Delete</button>
        """
        edit_btn = f"""
        <button class="btn-primary" data-category-action="editSearchCategory" data-args="{search_data}">Edit</button>
        """

        custom_base_type = details.get("base_type")
        try:
            custom_base_type = int(custom_base_type)
        except (TypeError, ValueError):
            custom_base_type = get_search_capability_category(cat_id) or cat_id

        custom_pills = [f"Custom ({cat_id} -> {custom_base_type})"]
        custom_pills_html = "".join(
            [
                f'<span class="category-badge">{escape(str(pill))}</span>'
                for pill in custom_pills
            ]
        )

        search_list_items += f"""
        <div class="category-item custom-category-item">
            <span class="category-emoji">{emoji}</span>
            <div class="category-details">
                <span class="category-name">{escape(str(name))}</span>
                <span class="category-mirrors">Hostnames: {escape(str(search_sources_str))}</span>
                <div class="category-subcategories">
                    {custom_pills_html}
                </div>
            </div>
            <div class="category-actions">
                {delete_btn}
                {edit_btn}
            </div>
        </div>
        """

    # Prepare hosters list for JS
    supported_categories_per_source = {
        source.initials: source.supported_categories
        for source in get_sources().values()
    }

    download_add_form_html = ""
    if can_add_download_category:
        download_add_form_html = """
        <div class="add-category-form category-list">
            <div class="category-item">
                <input type="text" id="newCategoryName" placeholder="New category name (a-z, 0-9, _)" pattern="[a-z0-9_]+" title="Lowercase letters, numbers and underscores only">
                <button class="btn-primary" onclick="addCategory()">Add</button>
            </div>
        </div>
        """

    search_add_form_html = ""
    if can_add_search_category:
        search_add_form_html = f"""
        <div class="add-category-form category-list">
            <div class="category-item">
                <select id="newSearchCategoryBase" style="flex: 1;">
                    <option value="" disabled selected>Select Base Category Type</option>
                    {base_category_options}
                </select>
                <button class="btn-primary" onclick="addSearchCategory()">Add Custom Category</button>
            </div>
        </div>
        """

    form_html = f"""
    <link rel="stylesheet" href="/static/categories.css">

    <div class="view-switch" id="category-switch" hidden>
      <button type="button" aria-controls="download-view">Download Categories</button>
      <button type="button" aria-controls="search-view">Search Categories</button>
    </div>
    <section id="download-view">
    <h3>Download Categories</h3>
    <p class="description">Manage categories used for organizing downloads in JDownloader.</p>
    <div class="category-list" id="downloadCategoryList">
        {download_list_items}
    </div>

    {download_add_form_html}

    </section>
    <section id="search-view">
    <h3>Search Categories</h3>
    <p class="description">Manage hostname whitelists for Newznab search categories.</p>
    <div class="category-list" id="searchCategoryList">
        {search_list_items}
    </div>

    {search_add_form_html}
    </section>

    <p>{render_button("Back", "secondary", {"onclick": "location.href='/'"})}</p>

    <script type="application/json" id="categories-config">{json_for_script(dict(ALL_HOSTERS=SHARE_HOSTERS, TIER1_HOSTERS=RECOMMENDED_HOSTERS, HOSTNAMES=get_hostnames(), SUPPORTED_CATEGORIES_PER_SOURCE=supported_categories_per_source))}</script>
    <script src="/static/categories.js"></script>
    """
    return render_form("Categories", form_html)
