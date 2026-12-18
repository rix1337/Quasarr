# -*- coding: utf-8 -*-

import os
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from quasarr.providers import shared_state
from quasarr.search.sources import templates
from quasarr.search.sources.helpers.custom_source import (
    DefinitionError,
    _compile_urls,
)
from quasarr.storage import template_overrides
from quasarr.storage.setup import site_editor, sites


class UrlTemplateTests(unittest.TestCase):
    def test_accepts_site_and_api_subdomain_addresses(self):
        urls = _compile_urls(
            {
                "release": "https://{host}/release/{slug}",
                "api": "https://api.{host}/start/d/{uid}",
            }
        )
        self.assertEqual("https://api.{host}/start/d/{uid}", urls["api"])

    def test_refuses_addresses_off_the_site(self):
        for template in (
            "https://other.invalid/{host}",
            "ftp://{host}/x",
            "https://{host}/{0}",
            "https://{host}/{a.b}",
        ):
            with self.assertRaises(DefinitionError, msg=template):
                _compile_urls({"x": template})

    def test_site_url_fills_the_configured_host(self):
        state = MagicMock()
        state.values = {"config": lambda _section: {"nx": "site.invalid"}}
        self.assertEqual(
            "https://site.invalid/release/abc",
            templates.site_url(state, "nx", "release", slug="abc"),
        )


class KnownKeyTests(unittest.TestCase):
    def test_every_shipped_template_keeps_all_its_keys(self):
        from quasarr.search.sources.helpers.custom_source import known_definition

        for key in templates.get_template_keys():
            shipped = templates.shipped_definition(key)
            self.assertEqual(shipped, known_definition(shipped, bundled=True), key)

    def test_imports_drop_keys_quasarr_does_not_read(self):
        import json

        from quasarr.search.sources.helpers.custom_suggest import import_template

        shared = templates.shipped_definition("mb")
        for name in ("key", "hooks", "capabilities"):
            shared.pop(name, None)
        shared["note"] = "from a forum"
        shared["download"] = {**shared["download"], "speed": "fast"}
        imported = import_template(json.dumps(shared))
        self.assertNotIn("note", imported)
        self.assertNotIn("speed", imported["download"])
        self.assertEqual(shared["list"], imported["list"])


class OverrideTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        values = dict(shared_state.values)
        lock = shared_state.lock
        self.addCleanup(lambda: setattr(shared_state, "values", values))
        self.addCleanup(lambda: setattr(shared_state, "lock", lock))
        shared_state.values = {}
        shared_state.lock = threading.Lock()
        shared_state.values["dbfile"] = os.path.join(self.folder.name, "Quasarr.db")
        templates._state.update(revision=None, templates={}, modified=set())
        self.addCleanup(
            templates._state.update, revision=None, templates={}, modified=set()
        )

    def test_changes_lay_over_the_shipped_template_and_reset_restores_it(self):
        shipped = templates.shipped_definition("nx")["urls"]["release"]
        changed = {"urls": {**templates.shipped_definition("nx")["urls"]}}
        changed["urls"]["release"] = "https://{host}/r/{slug}"

        template_overrides.save_override("nx", changed)

        self.assertTrue(templates.is_modified("nx"))
        source = templates.get_templates()["nx"]
        self.assertEqual("https://{host}/r/{slug}", source.spec["urls"]["release"])
        # the code hooks always stay the shipped ones
        self.assertIn("search", source.hooks)

        self.assertTrue(template_overrides.delete_override("nx"))
        self.assertFalse(templates.is_modified("nx"))
        self.assertEqual(
            shipped, templates.get_templates()["nx"].spec["urls"]["release"]
        )

    def test_refuses_parts_that_cannot_change_and_invalid_templates(self):
        with self.assertRaises(ValueError):
            template_overrides.save_override("mb", {"hooks": {}})
        with self.assertRaises(DefinitionError):
            template_overrides.save_override("mb", {"list": {"item": ""}})
        with self.assertRaises(ValueError):
            template_overrides.save_override("zz", {})
        self.assertEqual({}, template_overrides.load_overrides())

    def test_only_parts_that_differ_count_as_changes(self):
        shipped = templates.shipped_definition("mb")
        unchanged = {"feeds": shipped["feeds"], "list": shipped["list"]}
        self.assertEqual({}, site_editor._changed_parts("mb", unchanged))
        moved = {**unchanged, "feeds": [{"category": 2000, "url": "https://{host}/x/"}]}
        self.assertEqual(["feeds"], list(site_editor._changed_parts("mb", moved)))

    def test_the_wizards_whole_definition_only_changes_editable_parts(self):
        sent = {
            **templates.shipped_definition("mb"),
            "name": "Renamed",
            "hostname": "site.invalid",
            "language": "en",
            "hooks": {"feed": "search"},
        }
        self.assertEqual({}, site_editor._changed_parts("mb", sent))

    def test_the_wizard_edits_the_shipped_template_with_the_changes(self):
        template_overrides.save_override("nx", {"browser_solver": True})
        with patch.object(site_editor, "Config") as config:
            config.return_value.get.return_value = "site.invalid"
            definition = site_editor.builtin_definition("nx")
        self.assertTrue(definition["browser_solver"])
        self.assertEqual("site.invalid", definition["hostname"])
        self.assertEqual("nx", definition["key"])
        self.assertIn("hooks", definition)

    def test_legacy_solver_field_is_saved_as_browser_solver(self):
        template_overrides.save_override("nx", {"flaresolverr": True})
        stored = template_overrides.load_overrides()["nx"]
        self.assertTrue(stored["browser_solver"])
        self.assertNotIn("flaresolverr", stored)

    def test_previews_of_a_built_in_site_run_its_code_with_the_changes(self):
        from quasarr.api.config.custom_sources import _draft_source

        draft = templates.shipped_definition("nx")
        draft["urls"] = {**draft["urls"], "release": "https://{host}/r/{slug}"}
        source = _draft_source(draft)
        self.assertIn("search", source.hooks)
        self.assertEqual("https://{host}/r/{slug}", source.spec["urls"]["release"])

    def test_wizard_page_marks_the_steps_a_site_runs_in_code(self):
        from quasarr.storage.setup.custom_sources import custom_source_wizard_page

        with (
            patch.object(site_editor, "Config"),
            patch(
                "quasarr.web.editor.render_centered_html",
                side_effect=lambda content: content,
            ),
        ):
            page = custom_source_wizard_page(builtin="nx")
        self.assertIn('"code_steps": ["feed", "search", "download"]', page)

    def test_saved_changes_drop_keys_the_template_does_not_read(self):
        shipped = templates.shipped_definition("mb")
        changes = {"list": {**shipped["list"], "typo": 1}}
        changes["list"]["title"] = {**shipped["list"]["title"], "selectr": "h2"}
        template_overrides.save_override("mb", changes)
        stored = template_overrides.load_overrides()["mb"]
        self.assertNotIn("typo", stored["list"])
        self.assertNotIn("selectr", stored["list"]["title"])
        self.assertEqual(shipped["list"]["title"], stored["list"]["title"])

    def test_removing_a_changed_site_clears_the_address_and_keeps_the_changes(self):
        template_overrides.save_override("mb", {"browser_solver": True})
        with patch.object(sites, "Config") as config:
            self.assertTrue(sites.remove_site("mb"))
            config.return_value.save.assert_called_once_with("mb", "")
        self.assertTrue(templates.is_modified("mb"))


class ConcurrentTemplateLoadTests(unittest.TestCase):
    @staticmethod
    def arrive(index):
        time.sleep(0.03 * index)
        return templates.get_templates()

    def test_first_concurrent_requests_all_see_every_template(self):
        from concurrent.futures import ThreadPoolExecutor

        load = templates._load

        def slow_load(key):
            time.sleep(0.01)
            return load(key)

        with (
            patch.object(templates, "_load", slow_load),
            patch.dict(templates._shipped, clear=True),
            patch.dict(
                templates._state, {"revision": None, "templates": {}}, clear=False
            ),
        ):
            with ThreadPoolExecutor(max_workers=8) as pool:
                # later arrivals meet the set while the first one is still loading it
                results = list(pool.map(self.arrive, range(8)))
            sizes = [len(result) for result in results]
        self.assertEqual({len(templates.get_template_keys())}, set(sizes))

    def test_the_revision_is_published_after_the_templates_it_names(self):
        order = []

        class Recording(dict):
            def __setitem__(self, key, value):
                order.append(key)
                super().__setitem__(key, value)

        with patch.object(templates, "_state", Recording(templates._state)):
            templates._state["revision"] = None
            templates._state["templates"] = {}
            order.clear()
            templates.get_templates()
        self.assertEqual(["templates", "modified", "revision"], order)


if __name__ == "__main__":
    unittest.main()
