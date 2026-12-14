# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""The site wizard: users add sites Quasarr does not ship a template for.

Everything a site returns is untrusted. The page shows it only through
``textContent`` and element properties. The site preview renders in a
sandboxed frame that runs only Quasarr's picker script and follows no links.
"""

import re

from bottle import abort

from quasarr.search.sources.helpers.custom_source import known_definition
from quasarr.search.sources.helpers.custom_suggest import FIELD_COLORS
from quasarr.storage.custom_sources import load_definitions
from quasarr.web.editor import render_editor

_KEY_REGEX = re.compile(r"^[c-z][1-9]$")

# Quasarr categories a user site can serve, in the order the wizard shows them
WIZARD_CATEGORIES = [
    {"id": 2000, "name": "Movies"},
    {"id": 5000, "name": "TV shows"},
    {"id": 3000, "name": "Music"},
    {"id": 7000, "name": "Books"},
]


def custom_source_wizard_page(key=None, onboarding=False, builtin=None):
    """The site wizard: a new site, an own site, or a built-in one (``builtin`` key)."""
    definition = None
    builtin_state = None
    if builtin is not None:
        from quasarr.storage.setup.site_editor import builtin_definition, template_state

        definition = builtin_definition(builtin)
        state = template_state(builtin)
        builtin_state = {
            "key": state["key"],
            "modified": state["modified"],
            "code_steps": state["code_steps"],
            "parts": state["parts"],
            "shipped": state["shipped"],
        }
    elif key is not None:
        if not _KEY_REGEX.match(key):
            abort(404, "Unknown site")
        definition = load_definitions().get(key)
        if definition is None:
            abort(404, "Unknown site")
        # a site saved before keys were checked may hold some Quasarr does not read
        try:
            definition = known_definition(definition, keep=("key", "schema", "enabled"))
        except Exception:
            pass
    config = {
        "definition": definition,
        "builtin": builtin_state,
        "categories": WIZARD_CATEGORIES,
        "colors": FIELD_COLORS,
        "sites_url": "/" if onboarding else "/hostnames",
    }
    title = (
        f"Edit {definition.get('name') or key or builtin}"
        if definition
        else "Add a site"
    )
    return render_editor(title, config)


def setup_custom_source_pages(app, onboarding=False):
    """The wizard pages; onboarding returns to its own sites page."""

    @app.get("/sources/custom")
    def new_custom_source():
        return custom_source_wizard_page(onboarding=onboarding)

    @app.get("/sources/custom/<key>")
    def edit_custom_source(key):
        return custom_source_wizard_page(key, onboarding=onboarding)
