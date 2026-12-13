"""Offline editor round trips. Run with uv run --with playwright python -m unittest discover -s tests -p browser_editor.py."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from test_custom_source import make_definition

from quasarr.api.packages import _render_queue_item
from quasarr.api.statistics.chart import render_history_charts
from quasarr.providers.html_templates import render_centered_html
from quasarr.search.sources.templates import get_template_keys
from quasarr.storage.setup.custom_sources import custom_source_wizard_page
from quasarr.storage.setup.site_editor import _changed_parts


class EditorBrowserTests(unittest.TestCase):
    def setUp(self):
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(
            locale="es", viewport={"width": 390, "height": 820}
        )
        self.page.set_default_timeout(5000)
        self.page.route("**/*", self.serve)

    def serve(self, route):
        path = route.request.url.removeprefix("https://ui.invalid")
        if path.startswith("/static/"):
            return route.fulfill(path=Path("quasarr/web") / path.lstrip("/"))
        if path == "/":
            return route.fulfill(body=self.html, content_type="text/html")
        if path == "/api/captcha/pending":
            self.assertEqual(route.request.headers.get("x-api-key"), "fixture")
            return route.fulfill(json={"count": self.pending})
        if path.endswith("/template/changes"):
            return route.fulfill(json={"success": True, "changed": []})
        return route.abort()

    def test_chart_details_are_text_and_legends_are_independent(self):
        name = "</script><b>Sample</b>" + "x" * 100
        self.pending = 0
        history = {
            "days": ["01", "02"],
            "series": {
                key: [1, 2]
                for key in ("packages", "failed", "auto", "manual", "decrypt_failed")
            },
            "hosts": [2, 2],
            "issues": [1, 1],
            "timeouts": [0, 0],
            "issue_hosts": [[name], [name]],
            "timeout_hosts": [[], []],
        }
        with (
            patch(
                "quasarr.providers.html_templates.Config",
                return_value={"key": "fixture"},
            ),
            patch(
                "quasarr.providers.html_templates.is_auth_enabled", return_value=False
            ),
        ):
            self.html = render_centered_html(render_history_charts(history))
        self.page.goto("https://ui.invalid/")
        self.assertEqual(self.page.locator(".hist-legend button").count(), 8)
        self.page.locator("#dl-legend button").first.click()
        self.assertEqual(self.page.locator("#dl-legend .off").count(), 1)
        self.assertEqual(self.page.locator("#iss-legend .off").count(), 0)
        self.page.locator("#iss-svg").hover()
        tip = self.page.locator("#iss-tip")
        tip.wait_for(state="visible")
        self.assertIn(name, tip.inner_text())
        self.assertLessEqual(
            tip.bounding_box()["width"],
            self.page.locator("#iss-wrap").bounding_box()["width"],
        )
        self.assertEqual(tip.locator("b").count(), 1)

    def test_package_modal_and_live_badge_preserve_user_data(self):
        title = 'Example "A" & <b>sample</b>'
        card = _render_queue_item(
            dict(filename=title, cat="movies", nzo_id="example", percentage=20)
        )
        self.pending = 2
        with (
            patch(
                "quasarr.providers.html_templates.Config",
                return_value={"key": "fixture"},
            ),
            patch(
                "quasarr.providers.html_templates.is_auth_enabled", return_value=False
            ),
        ):
            self.html = render_centered_html(
                f'<div id="packages-content">{card}</div><script src="/static/packages.js"></script>'
            )
        self.page.goto("https://ui.invalid/")
        self.page.locator("#captcha-badge").wait_for()
        self.assertEqual(self.page.locator("#captcha-badge").inner_text(), "2")
        self.page.locator('[data-action="info"]').click()
        modal = self.page.locator("#global-modal-content")
        modal.wait_for(state="visible")
        self.assertIn(title, modal.inner_text())
        self.assertEqual(modal.locator("b").count(), 0)
        self.page.evaluate("""() => {
            document.body.append(uiMessage('Results found: {count}', {count: 7}));
        }""")
        for code, expected in (
            ("de", "Treffer: 7"),
            ("fr", "Résultats : 7"),
            ("es", "Resultados: 7"),
            ("en", "Results found: 7"),
        ):
            self.page.select_option("#ui-language", code)
            self.page.get_by_text(expected, exact=True).wait_for()
            self.assertIn(title, modal.inner_text())
            self.assertEqual(modal.locator("b").count(), 0)
        self.pending = 0
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.locator("#captcha-badge").wait_for(state="hidden")
        self.assertTrue(modal.is_visible())

    def review(self):
        self.page.locator("#wizard-steps [data-step=save] button").click()
        return json.loads(self.page.locator("#w-template").input_value())

    def test_search_categories_can_differ_from_feeds(self):
        draft = make_definition(hostname="demo.invalid")
        with patch(
            "quasarr.storage.setup.custom_sources.load_definitions",
            return_value={"c1": draft},
        ):
            self.html = custom_source_wizard_page(key="c1")
        self.page.goto("https://ui.invalid/")
        reviewed = self.review()
        for part in ("feeds", "list", "search", "download"):
            self.assertEqual(reviewed[part], draft[part])
        self.page.locator("#wizard-steps [data-step=feed] button").click()
        self.page.locator("#cat-3000").check()
        self.assertEqual(self.review()["search"]["categories"], [2000, 3000])

    def test_untouched_builtins_send_no_changes(self):
        with (
            patch("quasarr.storage.setup.site_editor.Config") as config,
            patch("quasarr.storage.template_overrides.load_overrides", return_value={}),
        ):
            config.return_value.get.return_value = "demo.invalid"
            for key in get_template_keys():
                with self.subTest(key=key):
                    self.html = custom_source_wizard_page(builtin=key)
                    self.page.goto("https://ui.invalid/")
                    with self.page.expect_request("**/template/changes") as sent:
                        self.review()
                    self.assertEqual(
                        _changed_parts(key, sent.value.post_data_json["template"]), {}
                    )
