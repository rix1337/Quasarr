"""Offline editor round trips. Run with uv run --with playwright python -m unittest discover -s tests -p browser_editor.py."""

import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from test_custom_source import make_definition

from quasarr.providers.html_templates import render_centered_html, render_success
from quasarr.search.sources.templates import get_template_keys
from quasarr.storage.setup.custom_sources import custom_source_wizard_page
from quasarr.storage.setup.site_editor import _changed_parts
from quasarr.web import captcha, setup
from quasarr.web.packages import _render_queue_item, render_packages
from quasarr.web.sites import render_site_page, render_sites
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
            return route.fulfill(
                path=Path("quasarr/web") / path.split("?")[0].lstrip("/")
            )
        if path.split("?")[0] == "/":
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

    def site(self, key="AB", **extra):
        return {
            "kind": "builtin",
            "key": key,
            "name": key,
            "hostname": f"{key.lower()}.invalid",
            "state": "ok",
            "status": "Working",
            "needs_login": False,
            "missing": [],
            "modified": False,
            "lang": "de",
            "language": "German",
            "flag": "",
            "kinds": ["Movies"],
            **extra,
        }

    def route_site(self, sites):
        def detail(route):
            key = route.request.url.split("/")[-2].upper()
            site = next(s for s in sites if s["key"] == key)
            route.fulfill(
                json={
                    "success": True,
                    "configured": True,
                    **site,
                    "issue": None,
                    "days": [{"day": "2026-12-01", "state": "ok"}],
                    "edit_url": f"/sites/edit/{key.lower()}",
                }
            )

        self.page.route("**/api/sites/*/detail", detail)
        self.page.route(
            re.compile(r"/api/sites(\?view=list)?$"),
            lambda r: r.fulfill(
                json=dict(success=True, sites=sites, catalog=[], issue_count=0)
            ),
        )

    def test_template_sharing_without_clipboard_access(self):
        self.pending = 0
        self.page.add_init_script(
            "Object.defineProperty(navigator, 'clipboard', {value: undefined})"
        )
        self.route_site([self.site("C1", kind="custom", name="Example", enabled=True)])
        self.page.route(
            "**/api/custom-sources/c1/export",
            lambda r: r.fulfill(json=dict(success=True, module="Sample <template>")),
        )
        self.render_fixture(
            lambda: render_site_page({"onboarding": False, "key": "C1"})
        )
        # the Share row sits in the Setup group of a custom site
        self.page.get_by_role("button", name="Compartir").click()
        self.page.get_by_role("button", name="Seleccionar lector").click()
        self.assertEqual(
            self.page.evaluate("getSelection().toString()"), "Sample <template>"
        )
        self.assertIn("Copiar", self.page.locator("dialog [role=status]").inner_text())

    def test_mobile_site_page_opens_the_broken_part_and_keeps_removal_apart(self):
        self.pending = 0
        self.route_site(
            [
                self.site(
                    "AB",
                    state="warn",
                    needs_login=True,
                    missing=["Login"],
                    login_user="",
                    modified=True,
                )
            ]
        )
        self.render_fixture(
            lambda: render_site_page({"onboarding": False, "key": "AB"})
        )
        page = self.page
        page.locator(".detail").wait_for()
        # only the broken Login row starts open
        self.assertEqual(
            page.locator(".row[aria-expanded=true]").evaluate_all(
                "rows => rows.map(row => row.dataset.row)"
            ),
            ["login"],
        )
        self.assertTrue(page.locator("#login-form input[type=password]").is_visible())
        field = page.locator("#login-form input").first
        self.assertGreaterEqual(field.bounding_box()["height"], 44)
        self.assertEqual(
            field.evaluate("input => getComputedStyle(input).fontSize"), "16px"
        )
        # removal is the last, red row, apart from the setup rows
        remove = page.locator(".remove-site")
        self.assertTrue(remove.is_visible())
        self.assertTrue(remove.evaluate("el => el.classList.contains('row-danger')"))
        last = page.locator(".detail .group").last
        self.assertTrue(last.locator(".remove-site").is_visible())
        # a modified reader can be undone from its row
        page.locator('.row[data-row="reader"]').first.wait_for()

    def test_sites_first_run_then_fix_login_and_services(self):
        self.pending = 0
        broken = self.site(
            "AB",
            state="warn",
            needs_login=True,
            missing=["Login", "Radarr or Sonarr"],
            login_user="",
        )
        configured = []
        calls = {"apply": [], "credentials": []}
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
            "**/api/sites/plan",
            lambda route: route.fulfill(
                json={
                    "success": True,
                    "lines": [
                        {
                            "hostname": "ab.invalid",
                            "key": "AB",
                            "kind": "new",
                            "previous": "",
                            "error": "",
                        },
                        {
                            "hostname": "odd.invalid",
                            "key": None,
                            "kind": "check",
                            "previous": "",
                            "error": "",
                        },
                    ],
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
                            "hostname": "odd.invalid",
                            "verified": [],
                            "possible": [{"key": "QR"}, {"key": "QS"}],
                            "added_as": None,
                        }
                    ],
                }
            ),
        )

        def apply(route):
            body = route.request.post_data_json
            calls["apply"].append(body)
            sites = body["sites"]
            if sites[0]["hostname"]:
                configured.append(broken)
                applied = [dict(key="AB", hostname="ab.invalid", previous="")]
            else:
                configured.clear()
                applied = []
            route.fulfill(json={"success": True, "applied": applied, "failed": []})

        self.page.route("**/api/sites/apply", apply)

        def credentials(route):
            calls["credentials"].append(route.request.post_data_json)
            configured[:] = [self.site("AB", needs_login=True, login_user="me")]
            route.fulfill(json={"success": True})

        self.page.route("**/api/hostnames/check-credentials/ab", credentials)
        self.page.route(
            "**/api/sites/ab/verify",
            lambda route: route.fulfill(json={"success": True, "ok": True, "rows": 4}),
        )
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        page = self.page
        page.locator("#tab-list").click()
        page.locator("#add-list").fill("ab = ab.invalid\nodd.invalid")
        page.locator("#add-list-go").click()
        page.locator("#plan").wait_for()
        # an address Quasarr cannot place becomes a question, not a blocked step
        need = page.locator(".legend-button.need")
        need.wait_for()
        if need.get_attribute("aria-expanded") == "false":
            need.click()
        page.locator(".question").get_by_role("button", name="QR").wait_for()
        page.locator(".question a").get_by_text("Enseñar").wait_for()
        page.locator("#apply").click()
        page.locator("#undo-toast").wait_for()
        self.assertEqual(
            calls["apply"][0], {"sites": [{"key": "AB", "hostname": "ab.invalid"}]}
        )
        card = page.locator("#need-AB")
        card.wait_for()
        self.assertEqual(page.locator(".sites-shortcut .nav-count").inner_text(), "1")
        self.assertTrue(page.locator("#plan").is_hidden())
        self.assertEqual(
            card.locator(".fix-text a").evaluate_all("links => links.map(a => a.hash)"),
            ["#radarrUrl"],
        )
        self.assertEqual(card.locator("a.need-head").get_attribute("href"), "/sites/ab")
        # undo goes back to the previous address, which was none
        page.locator("#undo-toast button").click()
        page.locator("#need-AB").wait_for(state="detached")
        self.assertEqual(calls["apply"][-1], {"sites": [{"key": "AB", "hostname": ""}]})
        configured.append(broken)
        page.goto("about:blank")
        page.goto("https://ui.invalid/")
        card = page.locator("#need-AB")
        card.wait_for()

        # a half-typed login survives a board refresh
        card.locator("input[type=password]").fill("secret")
        page.evaluate(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))"
        )
        card.locator("input[type=text]").fill("me")
        card.locator("button[type=submit]").click()
        page.locator("#working-list #site-AB").wait_for()
        self.assertEqual(calls["credentials"], [{"user": "me", "password": "secret"}])
        # a working row is quiet: just the offers
        self.assertNotIn("Funciona", page.locator("#site-AB .row-sub").inner_text())

        # the deep link from the setup checklist opens the login form
        configured.append(broken)
        page.goto("about:blank")
        page.goto("https://ui.invalid/#login-AB")
        page.locator("#need-AB input").first.wait_for()
        self.assertTrue(
            page.evaluate("document.activeElement.closest('#need-AB') !== null")
        )

        # onboarding explains that services follow and enables Continue
        self.render_fixture(
            lambda: render_sites({"onboarding": True, "import_url": "", "max": 40})
        )
        page.locator("#need-AB").wait_for()
        self.assertEqual(page.locator("#need-AB .fix-text a").count(), 0)
        self.assertTrue(page.locator("#finish").is_enabled())

    def test_add_sheet_segments_enable_their_own_action(self):
        self.pending = 0
        self.route_sites([self.site("AB"), self.site("CD")])
        self.render_fixture(
            lambda: render_sites(
                {
                    "onboarding": False,
                    "import_url": "https://lists.invalid/x?token=SECRET",
                    "max": 40,
                }
            )
        )
        page = self.page
        page.locator("#working-list .row").first.wait_for()
        self.assertTrue(page.locator("#add-sheet").is_hidden())
        page.locator("#add-button").click()
        page.locator("#add-sheet").wait_for()
        page.locator("#tab-list").click()
        chip = page.locator("#list-chip").inner_text()
        self.assertIn("lists.invalid", chip)
        self.assertNotIn("SECRET", chip)
        for tab, field, go, text in [
            ("address", "#add-address", "#add-address-go", "one.invalid"),
            ("list", "#add-list", "#add-list-go", "xy = one.invalid\ntwo.invalid"),
        ]:
            page.locator("#tab-" + tab).click()
            self.assertTrue(page.locator(field).is_visible(), tab)
            self.assertTrue(page.locator(go).is_disabled(), tab)
            page.locator(field).fill(text)
            self.assertTrue(page.locator(go).is_enabled(), tab)
        page.keyboard.press("Escape")
        self.assertTrue(page.locator("#add-sheet").is_hidden())

    def route_sites(self, sites, catalog=()):
        self.page.route(
            "**/api/sites",
            lambda r: r.fulfill(
                json=dict(
                    success=True, sites=sites, catalog=list(catalog), issue_count=0
                )
            ),
        )

    def test_first_run_shows_supported_sites_and_explains_the_disabled_button(self):
        self.pending = 0
        catalog = [
            {
                "key": key,
                "added": False,
                "lang": "de",
                "language": "German",
                "flag": "",
                "kinds": ["Movies"],
                "needs_login": False,
                "needs_account": False,
                "invite_only": False,
                "needs_browser_solver": False,
            }
            for key in ("AB", "CD", "EF")
        ]
        self.route_sites([], catalog)
        self.render_fixture(
            lambda: render_sites({"onboarding": True, "import_url": "", "max": 40})
        )
        page = self.page
        page.locator("#hero").wait_for()
        # first run: the Add sheet is inline, not a popover
        self.assertTrue(page.locator("#add-sheet").is_visible())
        page.locator("#catalog-row").click()
        self.assertEqual(page.locator(".catalog-entry").count(), 3)
        self.assertTrue(page.locator("#finish").is_disabled())
        self.assertTrue(page.locator("#finish-why").is_visible())
        self.assertEqual(
            page.locator("#finish").evaluate(
                "button => getComputedStyle(button).opacity"
            ),
            "0.5",
        )
        # an entry starts the Address segment with its key
        page.locator(".catalog-entry").first.click()
        self.assertEqual(page.locator("#add-address").input_value(), "")
        self.assertEqual(page.locator("#key-pick-badge").inner_text(), "AB")

    def test_phone_add_sheet_is_a_modal_dialog(self):
        self.pending = 0
        self.route_sites([self.site("AB"), self.site("CD")])
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        page = self.page
        page.locator("#working-list .row").first.wait_for()
        page.locator("#add-button").click()
        sheet = page.locator("#add-sheet")
        self.assertEqual(sheet.get_attribute("role"), "dialog")
        self.assertEqual(sheet.get_attribute("aria-modal"), "true")
        title = sheet.get_attribute("aria-labelledby")
        self.assertEqual(page.locator("#" + title).inner_text(), "Añadir sitios")
        self.assertTrue(page.evaluate("document.getElementById('working').inert"))
        # Tab and Shift+Tab never leave the sheet
        for key in ["Tab"] * 6 + ["Shift+Tab"] * 8:
            page.keyboard.press(key)
            self.assertTrue(
                page.evaluate(
                    "document.getElementById('add-sheet').contains(document.activeElement)"
                ),
                key,
            )
        page.keyboard.press("Escape")
        self.assertTrue(sheet.is_hidden())
        self.assertFalse(page.evaluate("document.getElementById('working').inert"))
        self.assertTrue(page.evaluate("document.activeElement.id === 'add-button'"))

    def test_language_and_offer_filters_combine_in_the_filter_menu(self):
        self.pending = 0
        sites = [self.site(key) for key in ("AB", "AC", "AD", "AE", "AF")]
        sites += [
            self.site("CD", lang="en", language="English", kinds=["TV"]),
            self.site("EF", lang="en", language="English", kinds=["Movies", "TV"]),
            self.site("GH", lang="en", language="English", kinds=["TV"]),
        ]
        self.route_sites(sites)
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        page = self.page
        page.locator("#working-list .row").first.wait_for()
        page.locator("#filter-button").click()
        self.assertEqual(page.locator(".facet-button").count(), 4)
        page.locator("[data-facet=lang][data-value=en]").click()
        self.assertEqual(page.locator("#working-list .row").count(), 3)
        self.assertEqual(
            page.locator("[data-facet=lang][data-value=en]").get_attribute(
                "aria-pressed"
            ),
            "true",
        )
        page.locator("[data-facet=kind][data-value=Movies]").click()
        self.assertEqual(page.locator("#working-list .row").count(), 1)
        self.assertEqual(page.evaluate("location.hash"), "#lang=en&kind=Movies")
        # a second value in one group widens (OR)
        page.locator("[data-facet=lang][data-value=de]").click()
        self.assertEqual(page.locator("#working-list .row").count(), 6)
        page.locator("[data-facet=lang][data-value=de]").click()
        # the filters survive a reload through the hash
        page.reload()
        page.locator("#working-list .row").first.wait_for()
        self.assertEqual(page.locator("#working-list .row").count(), 1)

    def test_a_group_with_one_value_has_no_filter_row(self):
        self.pending = 0
        self.route_sites([self.site("AB"), self.site("CD")])
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        self.page.locator("#working-list .row").first.wait_for()
        self.assertTrue(self.page.locator("#facets").is_hidden())

    def test_a_switched_off_site_is_switched_on_from_the_overview(self):
        self.pending = 0
        calls = []
        sites = [
            self.site("AB"),
            self.site("C1", kind="custom", name="Mine", enabled=False, state="warn"),
        ]

        def switch(route):
            calls.append(route.request.post_data_json)
            sites[1]["enabled"] = True
            route.fulfill(json={"success": True, "enabled": True})

        self.page.route("**/api/sites/c1/enabled", switch)
        self.route_sites(sites)
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        page = self.page
        page.locator("#off-list .row-action").click()
        page.locator("#working-list #site-C1").wait_for()
        self.assertEqual(calls, [{"enabled": True}])
        self.assertEqual(page.locator("#off-list .row").count(), 0)

    def test_the_add_deep_link_opens_the_sheet_and_cleans_the_url(self):
        self.pending = 0
        self.route_sites([self.site("AB")])
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        page = self.page
        page.goto("https://ui.invalid/?add=ab.invalid&x=1")
        page.locator("#add-sheet").wait_for()
        self.assertEqual(page.locator("#add-address").input_value(), "ab.invalid")
        self.assertEqual(page.evaluate("location.search"), "?x=1")

    def test_testing_a_failing_site_again_moves_it_to_working(self):
        self.pending = 0
        failing = self.site("CD", state="error", status="Last search failed: x")
        self.route_sites([failing, self.site("EF")])
        self.page.route(
            "**/api/sites/cd/verify",
            lambda r: r.fulfill(json={"success": True, "ok": True, "rows": 3}),
        )
        self.render_fixture(
            lambda: render_sites({"onboarding": False, "import_url": "", "max": 40})
        )
        page = self.page
        card = page.locator("#need-CD")
        card.locator(".actions .btn-primary").click()
        page.locator("#need-CD.fixed").wait_for()
        page.locator("#working-list #site-CD").wait_for(timeout=6000)
        self.assertTrue(page.locator("#undo-toast").is_visible())

    def test_site_page_has_one_primary_button_at_phone_and_desktop_width(self):
        self.pending = 0
        self.route_site(
            [
                self.site(
                    "AB",
                    state="warn",
                    needs_login=True,
                    missing=["Login"],
                    login_user="",
                )
            ]
        )
        for width in (390, 1280):
            self.page.set_viewport_size({"width": width, "height": 820})
            self.render_fixture(
                lambda: render_site_page({"onboarding": False, "key": "AB"})
            )
            self.page.locator(".detail").wait_for()
            self.assertEqual(
                self.page.locator(".site-page .btn-primary:visible").count(), 1, width
            )

    def test_solve_link_selects_its_package_at_narrow_width(self):
        self.pending = 1
        self.page.set_viewport_size({"width": 320, "height": 700})
        item = dict(
            type="protected",
            name="Sample",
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

    def test_the_editor_has_a_back_link_and_hidden_fields_stay_hidden(self):
        self.pending = 0
        self.render_fixture(custom_source_wizard_page)
        crumb = self.page.locator(".crumb-up")
        expect(crumb).to_be_visible()
        expect(crumb).to_have_attribute("href", "/sites")
        expect(self.page.locator("#w-browser-solver")).to_have_count(0)

    def test_editor_retries_a_browser_check_without_setup_links(self):
        self.pending = 0
        requests = []

        def page(route):
            payload = route.request.post_data_json
            requests.append(bool(payload.get("browser_solver")))
            route.fulfill(
                json={
                    "success": False,
                    "error": "Unavailable",
                    "suggest_browser_solver": not payload.get("browser_solver"),
                }
            )

        self.page.route("**/api/custom-sources/page", page)
        self.render_fixture(custom_source_wizard_page)
        self.page.fill("#w-hostname", "demo.invalid")
        self.page.click("#site-next")
        self.page.get_by_text("Unavailable").wait_for()
        self.assertEqual(requests, [False, True])
        self.assertEqual(
            self.page.locator(
                '#site-notes a[href^="/settings/browser_solver"]'
            ).count(),
            0,
        )
        notes = self.page.locator("#site-notes").inner_text()
        self.assertNotIn("browser", notes.lower())
        self.assertNotIn("Docker", notes)
        self.assertEqual(self.page.input_value("#w-hostname"), "demo.invalid")

    def test_site_issues_and_captchas_have_independent_navigation_counts(self):
        self.pending = 123
        self.issues = 12
        self.page.set_viewport_size({"width": 320, "height": 700})
        self.render_fixture(captcha.empty)
        sites = self.page.locator(".sites-shortcut")
        sites.wait_for()
        self.page.locator(".captcha-shortcut").wait_for()
        self.assertEqual(sites.get_attribute("href"), "/sites")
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
        self.assertEqual(self.page.locator(".primary-nav a:visible").count(), 8)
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
        destination = "https://demo.invalid/step?quasarr_lang=es"
        self.page.route(destination, lambda r: r.fulfill(body="Example"))
        button.click()
        self.page.wait_for_url(destination)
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

    def test_packages_refresh_survives_a_response_that_never_arrives(self):
        self.pending = 0
        self.page.clock.install()
        calls = []

        def contents(route):
            calls.append(route)
            if len(calls) > 1:
                route.fulfill(body="<p>Updated</p>", content_type="text/html")

        self.page.route("**/api/packages/content", contents)
        self.render_fixture(lambda: render_packages({"queue": []}, None))
        with self.page.expect_request("**/api/packages/content"):
            self.page.clock.fast_forward(5000)
        # A busy downloader may answer late. That is not a lost response yet.
        self.page.clock.fast_forward(50000)
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.page.evaluate("isFetching"))
        self.page.clock.fast_forward(11000)
        self.page.wait_for_function("!isFetching")
        self.page.clock.fast_forward(5000)
        self.page.locator("#packages-content").get_by_text("Updated").wait_for()
        self.assertEqual(len(calls), 2)

    def test_package_status_and_delete_warning_match_the_selected_row(self):
        self.pending = 1
        self.render_fixture(
            lambda: render_packages(
                {
                    "queue": [
                        dict(
                            type="protected",
                            name="Example",
                            cat="movies",
                            nzo_id="one",
                        ),
                        dict(
                            name="Example download",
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

    def test_delete_modal_mentions_the_script_only_for_pyload_packages(self):
        self.pending = 1
        rows = [
            dict(type="protected", name="A", cat="movies", nzo_id="one"),
            dict(name="B", cat="movies", nzo_id="two"),
        ]
        for pyload_ids in ((), ("one", "two")):
            self.render_fixture(
                lambda ids=pyload_ids: render_packages({"queue": rows}, None, ids)
            )
            for index in (0, 1):
                self.page.locator('[data-action="delete"]').nth(index).click()
                warning = self.page.locator(".modal-warning")
                expect(warning).to_contain_text("archivos")
                self.assertEqual(bool(pyload_ids), "pyLoad" in warning.inner_text())
                files = self.page.get_by_role("button", name="Eliminar paquete y")
                self.assertEqual(int(not pyload_ids and index == 1), files.count())
                self.page.get_by_role("button", name="Cancelar").click()

    def test_package_modal_and_live_badge_preserve_user_data(self):
        title = 'Example "A" & <b>sample</b>'
        card = _render_queue_item(
            dict(name=title, cat="movies", nzo_id="example", percentage=20)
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

    def test_a_built_in_editor_marks_locked_fields_read_only(self):
        self.pending = 0
        with (
            patch("quasarr.storage.setup.site_editor.Config") as config,
            patch("quasarr.storage.template_overrides.load_overrides", return_value={}),
        ):
            config.return_value.get.return_value = "demo.invalid"
            self.html = custom_source_wizard_page(builtin=get_template_keys()[0])
        self.page.goto("https://ui.invalid/")
        self.page.locator("html[lang=es]").wait_for()
        for field in ("w-hostname", "w-name", "w-language"):
            expect(
                self.page.locator(f"label[for='{field}'] .read-only-badge")
            ).to_be_visible()
        expect(self.page.locator("#w-hostname")).to_have_attribute("readonly", "")
        expect(self.page.locator("#w-hostname + .hint")).to_contain_text("Solo lectura")

    def test_a_refused_built_in_save_keeps_its_values_and_translation(self):
        with (
            patch("quasarr.storage.setup.site_editor.Config") as config,
            patch("quasarr.storage.template_overrides.load_overrides", return_value={}),
        ):
            config.return_value.get.return_value = "demo.invalid"
            self.html = custom_source_wizard_page(builtin=get_template_keys()[0])
        pattern = '"{domain}" does not contain both letters of "{shorthand}"'
        self.page.route(
            "**/api/sites/*/template",
            lambda route: route.fulfill(
                json={
                    "success": False,
                    "error": pattern,
                    "error_args": {"domain": "x.invalid", "shorthand": "ab"},
                }
            ),
        )
        self.page.goto("https://ui.invalid/")
        self.review()
        self.page.locator("#save").click()
        catalog = json.loads(Path("quasarr/web/static/i18n/es.json").read_text("utf-8"))
        text = (
            catalog[pattern]
            .replace("{domain}", "x.invalid")
            .replace("{shorthand}", "ab")
        )
        expect(self.page.locator("#save-notes")).to_contain_text(text)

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
