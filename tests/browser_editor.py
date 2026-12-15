"""Offline editor round trips. Run with uv run --with playwright python -m unittest discover -s tests -p browser_editor.py."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from test_custom_source import make_definition

from quasarr.providers.html_templates import render_centered_html, render_success
from quasarr.search.sources.templates import get_template_keys
from quasarr.storage.setup.custom_sources import custom_source_wizard_page
from quasarr.storage.setup.site_editor import _changed_parts
from quasarr.web import captcha, setup
from quasarr.web.packages import _render_queue_item, render_packages
from quasarr.web.sites import render_sites
from quasarr.web.statistics import render_history_charts


class EditorBrowserTests(unittest.TestCase):
    def setUp(self):
        self.issues = 0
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
        if path == "/api/sites?view=issues":
            self.assertEqual(route.request.headers.get("x-api-key"), "fixture")
            return route.fulfill(json={"success": True, "issue_count": self.issues})
        if path.endswith("/template/changes"):
            return route.fulfill(json={"success": True, "changed": []})
        return route.abort()

    def select_language(self, code):
        menu = self.page.locator(".menu-toggle")
        if menu.is_visible():
            menu.click()
        self.page.select_option("#ui-language", code)
        if menu.is_visible():
            menu.click()

    def render_fixture(self, render):
        with (
            patch(
                "quasarr.providers.html_templates.Config",
                return_value={"key": "fixture"},
            ),
            patch(
                "quasarr.providers.html_templates.is_auth_enabled", return_value=False
            ),
        ):
            self.html = render()
        # The picker assigns its field colors through CSS properties at runtime.
        self.assertNotIn(" style=", self.html)
        self.page.goto("https://ui.invalid/")
        self.page.locator("html[lang=es]").wait_for()
        self.assertEqual(
            self.page.locator(
                'script:not([src]):not([type="application/json"]), [onclick], [onsubmit]'
            ).count(),
            0,
        )

    def test_template_sharing_without_clipboard_access(self):
        self.pending = 0
        self.page.add_init_script(
            "Object.defineProperty(navigator, 'clipboard', {value: undefined})"
        )
        site = dict(
            kind="custom",
            key="C1",
            name="Example",
            hostname="sample.invalid",
            status="Working",
            state="ok",
            missing=[],
        )
        self.page.route(
            "**/api/sites",
            lambda r: r.fulfill(
                json=dict(success=True, sites=[site], catalog=[], issue_count=0)
            ),
        )
        self.page.route(
            "**/api/custom-sources/c1/export",
            lambda r: r.fulfill(json=dict(success=True, module="Sample <template>")),
        )
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        self.page.locator("#site-C1 summary").click()
        self.page.get_by_role("button", name="Compartir").click()
        self.page.get_by_role("button", name="Seleccionar plantilla").click()
        self.assertEqual(
            self.page.evaluate("getSelection().toString()"), "Sample <template>"
        )
        self.assertIn("Copiar", self.page.locator("dialog [role=status]").inner_text())

    def test_mobile_site_actions_keep_secondary_options_together(self):
        self.pending = 0
        sites = [
            dict(
                kind=kind,
                key=key,
                hostname="sample.invalid",
                status="Working",
                state="ok",
                missing=[],
                needs_login=login,
                modified=modified,
            )
            for key, kind, login, modified in (
                ("AB", "builtin", True, False),
                ("CD", "builtin", False, False),
                ("EF", "builtin", False, True),
                ("C1", "custom", False, False),
            )
        ]
        self.page.route(
            "**/api/sites",
            lambda r: r.fulfill(
                json=dict(success=True, sites=sites, catalog=[], issue_count=0)
            ),
        )
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        for site in sites:
            row = self.page.locator("#site-" + site["key"])
            row.locator("summary").click()
            *primary, edit, last = row.locator(".site-actions > *").evaluate_all(
                "buttons => buttons.map(button => {const r = button.getBoundingClientRect(); return r.y + r.height / 2;})"
            )
            self.assertAlmostEqual(edit, last, delta=1)
            self.assertTrue(all(top < edit for top in primary))

        # Mobile Safari resizes the visual viewport after the keyboard appears.
        self.page.locator("#site-CD .site-actions button").first.click()
        field = self.page.locator("#site-CD .inline-form input")
        field.evaluate("""input => {
            input.scrollIntoView({block: 'center'});
            Object.defineProperty(visualViewport, 'height', {value: 260});
            visualViewport.dispatchEvent(new Event('resize'));
        }""")
        box = field.bounding_box()
        self.assertGreaterEqual(box["y"], 0)
        self.assertLessEqual(box["y"] + box["height"], 260)

    def test_sites_first_run_then_fix_login_and_metadata(self):
        self.pending = 0
        site = {
            "kind": "builtin",
            "key": "AB",
            "name": "AB",
            "hostname": "ab.invalid",
            "state": "warn",
            "status": "Setup required",
            "needs_login": True,
            "missing": ["Login", "FlareSolverr", "Radarr or Sonarr"],
        }
        configured = []
        self.page.route(
            "**/api/sites",
            lambda route: route.fulfill(
                json={
                    "success": True,
                    "sites": configured,
                    "catalog": [],
                    "issue_count": len(configured),
                }
            ),
        )
        self.page.route(
            "**/api/sites/check",
            lambda route: route.fulfill(
                json={
                    "success": True,
                    "results": [
                        {
                            "hostname": "ab.invalid",
                            "verified": [{"key": "AB", "rows": 4}],
                            "possible": [],
                        }
                    ],
                }
            ),
        )

        def add(route):
            self.assertEqual(route.request.method, "PUT")
            self.assertEqual(route.request.post_data_json, {"hostname": "ab.invalid"})
            configured.append(site)
            route.fulfill(json={"success": True})

        self.page.route("**/api/sites/ab", add)
        self.page.route(
            "**/hostnames",
            lambda route: route.fulfill(content_type="text/html", body=self.html),
        )
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        self.page.goto("https://ui.invalid/hostnames")
        self.page.fill("#add-input", "ab.invalid")
        self.page.click("#add-check")
        self.page.click("#check-results .btn-primary")
        self.page.locator("#site-requirements").wait_for()
        self.assertEqual(
            self.page.locator(".sites-shortcut .nav-count").inner_text(), "1"
        )
        self.assertTrue(self.page.locator("#add-panel").is_hidden())
        self.assertEqual(
            self.page.locator("#site-requirements a").evaluate_all(
                "links => links.map(a=>a.hash)"
            ),
            ["#fsUrl", "#arrDetails", "#login-AB"],
        )
        self.page.click('a[href$="#login-AB"]')
        self.page.locator("#site-AB input[type=password]").wait_for()
        self.page.locator("#site-AB summary").click()
        self.assertEqual(
            self.page.locator(".edit-template").get_attribute("href"), "/sites/edit/ab"
        )
        self.page.fill("#site-filter", "other")
        self.assertTrue(self.page.locator("#site-AB").is_hidden())
        self.page.fill("#site-filter", "ab.invalid")
        self.assertTrue(self.page.locator("#site-AB").is_visible())
        self.render_fixture(
            lambda: render_sites({"onboarding": True, "import_url": "", "max": 40})
        )
        self.page.locator("#site-requirements").wait_for()
        self.assertEqual(self.page.locator("#site-requirements a").count(), 1)
        self.assertTrue(self.page.locator("#finish").is_enabled())

    def test_solve_link_selects_its_package_at_narrow_width(self):
        self.pending = 1
        self.page.set_viewport_size({"width": 320, "height": 700})
        item = dict(
            filename="[CAPTCHA not solved!] Sample",
            cat="movies",
            nzo_id="sample & test",
            percentage=0,
        )
        self.render_fixture(lambda: render_packages({"queue": [item]}, None))
        link = self.page.locator(".package-solve")
        self.assertEqual(
            link.get_attribute("href"), "/captcha?package_id=sample%20%26%20test"
        )
        self.assertGreaterEqual(link.bounding_box()["height"], 44)
        self.assertEqual(self.page.locator(".package-progress").count(), 0)
        self.page.click('[data-action="info"]')
        self.assertNotIn("0%", self.page.inner_text("#global-modal-content"))
        self.page.keyboard.press("Escape")
        self.assertLessEqual(
            self.page.evaluate("document.documentElement.scrollWidth"), 320
        )
        self.page.route("**/captcha?*", lambda r: r.fulfill(body="Example"))
        link.click()
        self.page.wait_for_url(
            "https://ui.invalid/captcha?package_id=sample%20%26%20test"
        )

    def test_editor_explains_when_a_browser_check_needs_setup(self):
        self.pending = 0
        self.page.route(
            "**/api/custom-sources/page",
            lambda route: route.fulfill(
                json={
                    "success": False,
                    "error": "Unavailable",
                    "suggest_flaresolverr": not route.request.post_data_json.get(
                        "flaresolverr"
                    ),
                    "missing_flaresolverr": True,
                }
            ),
        )
        self.render_fixture(custom_source_wizard_page)
        self.page.fill("#w-hostname", "demo.invalid")
        self.page.click("#site-next")
        link = self.page.locator('#site-notes a[href="/#fsUrl"]')
        link.wait_for()
        self.assertEqual(link.get_attribute("target"), "_blank")
        self.assertEqual(self.page.input_value("#w-hostname"), "demo.invalid")

    def test_site_issues_and_captchas_have_independent_navigation_counts(self):
        self.pending = 123
        self.issues = 12
        self.page.set_viewport_size({"width": 320, "height": 700})
        self.render_fixture(captcha.empty)
        sites = self.page.locator(".sites-shortcut")
        sites.wait_for()
        self.page.locator(".captcha-shortcut").wait_for()
        self.assertEqual(sites.get_attribute("href"), "/hostnames")
        self.assertEqual(sites.get_attribute("title"), "Sitios que requieren atención")
        self.assertEqual(sites.locator(".nav-count").inner_text(), "12")
        self.assertLessEqual(self.page.locator(".app-bar").bounding_box()["height"], 64)
        self.page.click(".menu-toggle")
        self.assertTrue(sites.is_hidden())
        self.assertEqual(self.page.locator("#sites-badge").inner_text(), "12")
        self.page.set_viewport_size({"width": 1200, "height": 800})
        self.assertTrue(self.page.locator("#sites-badge").is_visible())
        self.issues = 0
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.locator("#sites-badge").wait_for(state="hidden")
        self.assertEqual(self.page.locator("#captcha-badge").inner_text(), "123")

    def test_mobile_navigation_and_arriving_captcha(self):
        self.pending = 0
        self.render_fixture(captcha.empty)
        menu = self.page.locator(".menu-toggle")
        self.assertTrue(self.page.locator("#queue-empty").is_visible())
        menu.click()
        self.assertEqual(self.page.locator(".primary-nav a:visible").count(), 6)
        self.page.keyboard.press("Escape")
        self.assertTrue(self.page.locator(".primary-nav").is_hidden())
        self.assertTrue(menu.evaluate("(el) => el === document.activeElement"))
        self.pending = 3
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.locator("#queue-arrived a").wait_for()
        self.assertEqual(
            self.page.locator(".captcha-shortcut").get_attribute("href"), "/captcha"
        )
        self.assertEqual(
            self.page.locator(".captcha-shortcut .nav-count").inner_text(), "3"
        )
        self.page.set_viewport_size({"width": 1200, "height": 800})
        self.assertTrue(menu.is_hidden())
        self.assertEqual(self.page.locator("#captcha-badge").inner_text(), "3")
        self.assertTrue(self.page.locator(".primary-nav").is_visible())

    def test_challenge_installation_queue_and_manual_submission(self):
        self.pending = 2
        self.page.clock.install()
        self.render_fixture(
            lambda: captcha.challenge(
                "filecrypt",
                "abc",
                "Music",
                "https://demo.invalid/step",
                None,
                [("abc", "Music"), ("next", "Example")],
                "",
                csrf="example",
            )
        )
        self.assertEqual(self.page.locator(".challenge-main h3").inner_text(), "Music")
        button = self.page.locator("#open-provider")
        self.assertTrue(button.is_disabled())
        self.assertEqual(button.inner_text().strip(), "Abrir FileCrypt")
        ready = self.page.locator("#script-ready")
        self.assertTrue(ready.is_disabled())
        self.assertTrue(self.page.locator("#setup-guide").evaluate("el => el.open"))
        self.assertEqual(
            self.page.locator("#setup-guide a").evaluate_all(
                "links => links.map(link => link.getAttribute('href'))"
            ),
            ["https://www.tampermonkey.net/", "/captcha/filecrypt.user.js"],
        )
        self.page.clock.fast_forward(4000)
        self.assertTrue(ready.is_disabled())
        self.page.clock.fast_forward(1000)
        self.assertTrue(ready.is_enabled())
        self.assertTrue(button.is_disabled())
        ready.check()
        self.assertTrue(button.is_enabled())
        self.page.route(
            "https://demo.invalid/step", lambda r: r.fulfill(body="Example")
        )
        button.click()
        self.page.wait_for_url("https://demo.invalid/step")
        self.page.go_back()
        self.page.locator("#open-provider:enabled").wait_for()
        self.assertFalse(self.page.locator("#setup-guide").evaluate("el => el.open"))
        self.assertEqual(
            self.page.evaluate(
                "localStorage.getItem('hideFileCryptSetupInstructions')"
            ),
            "true",
        )
        self.page.locator("#setup-guide summary").click()
        ready.uncheck()
        self.assertTrue(button.is_disabled())
        self.assertTrue(ready.is_disabled())
        self.assertIsNone(
            self.page.evaluate("localStorage.getItem('hideFileCryptSetupInstructions')")
        )
        self.page.locator(".queue-meta a").click()
        self.assertEqual(
            self.page.locator("#waiting-packages a").get_attribute("href"),
            "/captcha?package_id=next",
        )
        self.page.locator("#manualSubmitDetails summary").click()
        self.page.fill("#links-input", "https://demo.invalid/file")
        self.page.route("**/captcha/bypass-submit", lambda r: r.fulfill(body="Example"))
        with self.page.expect_request("**/captcha/bypass-submit") as sent:
            self.page.locator("#bypass-form button").click()
        self.assertEqual(sent.value.method, "POST")
        for value in ("abc", "example", "https://demo.invalid/file"):
            self.assertIn(value, sent.value.post_data)

    def test_existing_provider_confirmations_are_independent(self):
        self.pending = 1
        self.page.add_init_script(
            "localStorage.setItem('hideRelease PageSetupInstructions', 'true')"
        )
        for provider in ("custom", "hide"):
            self.render_fixture(
                lambda provider=provider: captcha.challenge(
                    provider,
                    "abc",
                    "Example",
                    "https://demo.invalid/step",
                    None,
                    [],
                    "",
                    csrf="example",
                )
            )
            self.assertEqual(
                self.page.locator("#open-provider").is_enabled(), provider == "custom"
            )
            self.assertEqual(
                self.page.locator("#setup-guide a").last.get_attribute("href"),
                f"/captcha/{provider}.user.js",
            )

    def test_setup_countdown_respects_the_configured_delay(self):
        self.pending = 0
        self.page.clock.install()
        self.render_fixture(lambda: render_success("Example", timeout=3))
        button = self.page.locator("#nextButton")
        self.page.clock.fast_forward(2000)
        self.assertTrue(button.is_disabled())
        self.page.clock.fast_forward(1000)
        self.assertTrue(button.is_enabled())

    def test_setup_verifies_and_invalidates_changed_credentials(self):
        self.pending = 0
        self.render_fixture(setup.device_page)
        self.page.route(
            "**/api/verify_jdownloader",
            lambda r: r.fulfill(json={"success": True, "devices": ["Studio"]}),
        )
        self.page.fill("#user", "example")
        self.page.fill("#pass", "fixture")
        self.page.click("#verifyButton")
        self.page.locator("#deviceForm").wait_for()
        self.assertEqual(self.page.input_value("#device"), "Studio")
        self.page.fill("#user", "different")
        self.assertTrue(self.page.locator("#deviceForm").is_hidden())
        self.assertTrue(self.page.locator("#verifyButton").is_enabled())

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
        self.assertEqual(
            self.page.locator("#iss-legend .count").all_text_contents(), ["2", "1", "0"]
        )
        self.assertEqual(
            self.page.locator("#dl-legend .count").all_text_contents(), ["3", "3"]
        )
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

    def test_packages_pause_in_background_and_refresh_once_on_return(self):
        self.pending = 0
        self.page.clock.install()
        calls = []

        def contents(route):
            calls.append(route.request.url)
            route.fulfill(body="<p>Updated</p>", content_type="text/html")

        self.page.route("**/api/packages/content", contents)
        self.render_fixture(lambda: render_packages({"queue": []}, None))
        self.page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {value: true, configurable: true});
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        self.page.clock.fast_forward(15000)
        self.assertFalse(calls)
        self.page.evaluate("""() => {
            delete document.hidden;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        self.page.locator("#packages-content").get_by_text("Updated").wait_for()
        self.assertEqual(len(calls), 1)

    def test_package_status_and_delete_warning_match_the_selected_row(self):
        self.pending = 1
        self.render_fixture(
            lambda: render_packages(
                {
                    "queue": [
                        dict(
                            filename="[CAPTCHA not solved!] Example",
                            cat="movies",
                            nzo_id="one",
                        ),
                        dict(
                            filename="Example download",
                            cat="movies",
                            nzo_id="two",
                            percentage=20,
                        ),
                    ]
                },
                None,
            )
        )
        self.page.get_by_text("Descargando", exact=True).wait_for()
        self.page.locator("#packages-content h3").filter(
            has_text="Descargas en curso"
        ).wait_for()
        buttons = self.page.locator('[data-action="delete"]')
        buttons.first.click()
        self.page.locator(".modal-warning").filter(
            has_text="cola de CAPTCHA"
        ).wait_for()
        self.page.get_by_role("button", name="Cancelar").click()
        buttons.last.click()
        self.assertNotIn("CAPTCHA", self.page.locator(".modal-warning").inner_text())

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
        self.page.locator(".captcha-shortcut .nav-count").wait_for()
        self.assertEqual(
            self.page.locator(".captcha-shortcut .nav-count").inner_text(), "2"
        )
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
            self.page.keyboard.press("Escape")
            self.select_language(code)
            self.page.locator('[data-action="info"]').click()
            self.page.get_by_text(expected, exact=True).wait_for()
            self.assertIn(title, modal.inner_text())
            self.assertEqual(modal.locator("b").count(), 0)
        self.pending = 0
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.locator(".captcha-shortcut .nav-count").wait_for(state="hidden")
        self.assertTrue(modal.is_visible())

    def review(self):
        self.page.locator("#wizard-steps [data-step=save] button").click()
        return json.loads(self.page.locator("#w-template").input_value())

    def test_discovery_rechecks_examples_after_shared_search_layout_changes(self):
        self.pending = 0
        self.html = custom_source_wizard_page()
        draft = make_definition()
        draft["feeds"].append({"category": 5000, "url": "https://{host}/shows/"})
        for key in ("key", "hostname"):
            draft.pop(key)
        queries = []

        def wizard(route):
            path = route.request.url.split("/")[-1]
            data = route.request.post_data_json
            if path == "page":
                return route.fulfill(
                    json={
                        "success": True,
                        "templates": [{"key": "AB", "rows": 6, "starter": draft}],
                    }
                )
            if path == "suggest-search":
                return route.fulfill(
                    json={
                        "success": True,
                        "search": {"method": "get", "url": "https://{host}/?s={q}"},
                        "search_list": draft["list"],
                    }
                )
            if path != "preview":
                return route.abort()
            category = data["category"]
            if data["step"] == "feed":
                rows = [
                    {
                        "title": f"{word}.Sample.2026.1080p",
                        "link": f"https://example.invalid/{word}",
                        "imdb_id": f"tt{category}{index:03d}",
                    }
                    for index, word in enumerate(("First", "Second"))
                ]
                return route.fulfill(
                    json={"success": True, "parsed": 2, "rows": rows, "examples": rows}
                )
            follow = bool(data["definition"]["search"].get("follow"))
            query = data["query"]
            queries.append((category, query, follow))
            works = (
                category == 2000
                if not follow
                else category == 5000 or query.endswith("001")
            )
            return route.fulfill(
                json={
                    "success": True,
                    "table": [{"title": "Example"}],
                    "rows": [],
                    "query": query,
                    "parsed": int(works),
                    "quality": {"works": works, "matches": int(works)},
                }
            )

        self.page.route("**/api/custom-sources/*", wizard)
        self.page.goto("https://ui.invalid/")
        self.page.fill("#w-hostname", "example.invalid")
        self.page.click("#site-next")
        self.page.click(".template-actions .btn-secondary")
        self.page.click("#feed-next")
        self.page.locator("#search-options summary").first.click()
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.click("#search-discover")
        self.page.locator(".search-outcome.verified").nth(1).wait_for()
        self.assertIn((2000, "tt2000001", True), queries)
        self.assertEqual(self.page.input_value("#query-2000"), "Second Sample")

    def test_custom_template_search_and_recovery(self):
        self.html = custom_source_wizard_page()
        self.pending = 0
        draft = make_definition(
            search={
                "mode": "imdb",
                "categories": [2000],
                "url": "https://{host}/?s={q}",
            }
        )
        draft.pop("key")
        draft.pop("hostname")
        row = {
            "title": "Example.Movie.2026.1080p",
            "link": "https://example.invalid/first",
            "imdb_id": "tt1234567",
        }
        queries = []

        def wizard(route):
            path = route.request.url.split("/")[-1]
            data = route.request.post_data_json
            if path == "page":
                return route.fulfill(
                    json={
                        "success": True,
                        "templates": [{"key": "AB", "rows": 6, "starter": draft}],
                    }
                )
            if path == "imdb-lookup":
                return route.fulfill(
                    json={
                        "success": True,
                        "results": [{"imdb_id": "tt2345678", "title": "Sample"}],
                    }
                )
            if path == "test-download":
                return route.fulfill(
                    json={
                        "success": True,
                        "links": [["https://example.invalid/link", "Sample"]],
                    }
                )
            if path == "preview":
                if data["step"] == "feed":
                    return route.fulfill(
                        json={
                            "success": True,
                            "parsed": 1,
                            "rows": [row],
                            "examples": [row],
                        }
                    )
                query = data["query"]
                queries.append(query)
                ok = query == "tt2345678"
                return route.fulfill(
                    json={
                        "success": True,
                        "query": query,
                        "table": [{"title": "Music", "skipped": "link not found"}],
                        "rows": [],
                        "parsed": int(ok),
                        "matched_title": "Sample <b>One</b>" if ok else None,
                        "quality": {"works": ok, "matches": int(ok)},
                    }
                )
            return route.abort()

        self.page.route("**/api/custom-sources/*", wizard)
        self.page.goto("https://ui.invalid/")
        self.page.fill("#w-hostname", "example.invalid")
        self.page.click("#site-next")
        self.page.click(".template-actions .btn-secondary")
        self.page.click("#feed-next")
        self.page.locator(".search-outcome.unverified").wait_for()
        self.assertFalse(self.page.locator("#search-manual").is_visible())
        self.page.fill("#query-2000", "Sample")
        self.page.click("#search-test")
        status = self.page.locator(".search-outcome.verified")
        status.wait_for()
        self.assertIn("Sample <b>One</b>", status.inner_text())
        self.assertEqual(status.locator("b").count(), 0)
        self.assertEqual(queries, ["tt1234567", "tt2345678"])
        for code, label, reason in (
            ("fr", "Tester la recherche", "Lien introuvable"),
            ("de", "Suche prüfen", "Link fehlt"),
            ("es", "Probar búsqueda", "Falta el enlace"),
            ("en", "Test search", "link not found"),
        ):
            self.select_language(code)
            self.page.locator(f"html[lang={code}]").wait_for()
            self.assertEqual(self.page.inner_text("#search-test"), label)
            cells = self.page.locator("#search-results td")
            self.assertEqual(cells.first.text_content(), "Music")
            self.assertEqual(cells.last.text_content(), reason)
            self.assertEqual(self.page.input_value("#query-2000"), "Sample")
            self.assertLessEqual(
                self.page.evaluate("document.documentElement.scrollWidth"), 390
            )
        self.page.click("#search-next")
        self.page.click("#download-next")
        self.assertIn("Results found: 1", self.page.inner_text("#summary"))
        self.page.click("#wizard-steps [data-step=search] button")
        self.page.fill("#query-2000", "Different")
        self.assertEqual(status.count(), 0)
        self.assertNotIn("Results found", self.review_text())
        self.page.click("#wizard-steps [data-step=search] button")
        self.page.click("#feed-only")
        self.page.click("#download-next")
        self.assertNotIn("search", json.loads(self.page.input_value("#w-template")))

    def review_text(self):
        self.review()
        return self.page.inner_text("#summary")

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
