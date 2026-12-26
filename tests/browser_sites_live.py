"""Sites UI against the real Bottle backend with temporary storage and no network.

Run with uv run --with playwright python -m unittest discover -s tests -p browser_sites_live.py.
Only the outside world is replaced: page fetches, the feed trial, the list URL
download and the remote login check. Every step then reads the stored state.
"""

import json
import re
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from socketserver import ThreadingMixIn
from types import SimpleNamespace
from unittest.mock import Mock, patch
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from playwright.sync_api import expect, sync_playwright
from test_custom_source import make_definition

import quasarr.providers.sessions.dl as dl_session
from quasarr.i18n import LANGUAGES
from quasarr.providers import auth, shared_state, web_server
from quasarr.search.sources.helpers import custom_source, custom_suggest
from quasarr.search.sources.templates import get_template_keys, shipped_definition
from quasarr.storage import custom_sources
from quasarr.storage.config import Config
from quasarr.storage.setup import hostnames as hostnames_setup
from quasarr.storage.setup import sites as sites_setup
from quasarr.storage.sqlite_database import DataBase
from quasarr.storage.template_overrides import load_overrides, save_override

PAGE = custom_source.FetchResult("<html><body></body></html>", None, 200)


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class _Threaded(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    # a page loads many files at once; the default queue of 5 resets some
    request_queue_size = 128


def serve(app, setup=False):
    """The real Quasarr web server wrapper around a Bottle app, on a free port."""
    server = web_server.Server()
    server.routes = (app, threading.Event(), setup)
    httpd = make_server(
        "127.0.0.1", 0, server, server_class=_Threaded, handler_class=_Quiet
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


def new_definition():
    definition = make_definition()
    del definition["key"]
    return definition


def hostname_of(key):
    return str(Config("Hostnames").get(key) or "")


class SitesLiveTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.object(
                shared_state,
                "values",
                {
                    "dbfile": str(Path(tmp) / "Quasarr.db"),
                    "configfile": str(Path(tmp) / "Quasarr.ini"),
                    "internal_address": "http://127.0.0.1:1",
                    "external_address": "http://127.0.0.1:1",
                    "user_agent": "UA/1.0",
                    "sites": [key.upper() for key in get_template_keys()],
                    "config": Config,
                    "database": DataBase,
                },
            )
        )
        self.enterContext(patch.object(shared_state, "lock", None))
        # the developer's USER and PASS variables must not switch login on
        self.enterContext(patch.object(auth, "_AUTH_USER", ""))
        self.enterContext(patch.object(auth, "_AUTH_PASS", ""))
        Config("API").save("key", "synthetic-api-key")
        self.fed = []
        self.fetched = []
        self.trial = Mock(return_value=4)
        for target, replacement in (
            # both Radarr and Sonarr count as configured and no solver is needed
            ("quasarr.storage.setup.radarr.is_radarr_configured", lambda *_: True),
            ("quasarr.storage.setup.sonarr.is_sonarr_configured", lambda *_: True),
            ("quasarr.providers.utils.is_browser_solver_available", lambda *_: True),
        ):
            self.enterContext(patch(target, replacement))
        self.enterContext(patch.object(custom_source, "fetch_markup", self.fetch))
        self.enterContext(patch.object(custom_suggest, "detect_templates", self.detect))
        self.enterContext(patch.object(custom_suggest, "trial_feed_rows", self.trial))
        self.enterContext(
            patch.object(custom_suggest, "verify_definition", lambda *_: [])
        )
        self.enterContext(
            patch.object(
                hostnames_setup,
                "public_http_session",
                lambda: nullcontext(SimpleNamespace(get=self.download)),
            )
        )
        self.enterContext(
            patch.object(dl_session, "create_and_persist_session", return_value=True)
        )
        self.list_text = "AT = at.invalid\nBY = bytes.invalid"
        self.detected = []
        self.finish = Mock()
        self.enterContext(patch.object(web_server, "finish_setup_step", self.finish))

        self.problems = []
        self.expected_statuses = set()
        playwright = self.playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(
            locale="en", viewport={"width": 1000, "height": 900}
        )
        self.page.set_default_timeout(8000)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.on(
            "console",
            lambda m: m.type == "error" and self.problems.append(f"console: {m.text}"),
        )
        self.page.on("pageerror", lambda e: self.problems.append(f"pageerror: {e}"))
        self.page.on("requestfailed", self.failed)
        self.page.on("response", self.watch)
        self.addCleanup(self.assert_clean)

    # --- the outside world, replaced -------------------------------------------------
    def fetch(
        self, _state, url, _timeout, _browser_solver, data=None, *, allow_browser=True
    ):
        self.fetched.append(url)
        return PAGE

    def detect(self, _state, _markup, _url, hostname, fetch=None):
        return [m for host, m in self.detected if host == hostname]

    def download(self, url, **_options):
        self.fed.append(url)
        return nullcontext(
            SimpleNamespace(
                encoding="utf-8",
                iter_content=lambda _size: [self.list_text.encode()],
                raise_for_status=lambda: None,
            )
        )

    def failed(self, request):
        # the navigation bar's own pollers are cut off when a click leaves the page
        poller = request.url.endswith(
            ("/api/captcha/pending", "/api/sites?view=issues")
        )
        # WebKit calls the same cut-off "cancelled"
        if poller and request.failure in ("net::ERR_ABORTED", "cancelled"):
            return
        self.problems.append(f"request failed: {request.url} {request.failure}")

    def watch(self, response):
        if response.status >= 400 and response.status not in self.expected_statuses:
            self.problems.append(f"HTTP {response.status}: {response.url}")

    def assert_clean(self):
        self.assertEqual([], self.problems)

    # --- helpers ---------------------------------------------------------------------
    def start(self, setup=False):
        if setup:
            with patch.object(
                hostnames_setup.web_server, "serve_setup", side_effect=lambda app: app
            ):
                app = hostnames_setup.hostnames_config(shared_state)
        else:
            from quasarr.api import create_app

            app = create_app()
        httpd, self.base = serve(app, setup)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)

    def open(self, path):
        # a page that is still loading is aborted by leaving it: let it finish first
        if self.page.url != "about:blank":
            self.page.wait_for_load_state("networkidle")
        self.page.goto(self.base + path)

    def eventually(self, check, what):
        deadline = time.time() + 8
        while time.time() < deadline:
            value = check()
            if value:
                return value
            self.page.wait_for_timeout(50)
        self.fail(f"Backend never reached: {what}")

    def open_part(self, name):
        """The address and login rows open in place; the reader row is a link."""
        if name == "reader":
            return
        row = self.page.locator(f'.row[data-row="{name}"]')
        expect(row).to_be_visible()
        if row.get_attribute("aria-expanded") == "false":
            row.click()

    def remove_current_site(self):
        """Remove is the red row at the bottom; it acts at once and offers Undo."""
        self.page.locator(".remove-site").click()

    def segment_of(self, text):
        """The List takes lines, a link to a list and a shared reader; the Address one address."""
        value = text.strip()
        if re.fullmatch(r"https?://\S+", value) or value.startswith("{"):
            return "list"
        if "TEMPLATE" in value:
            return "list"
        return "list" if "\n" in value else "address"

    def open_sheet(self, segment):
        # the board decides between the open first-run sheet and the button once it has loaded
        expect(self.page.locator("#skeleton")).to_be_hidden()
        if self.page.locator("#add-sheet").is_hidden():
            self.page.locator("#add-button").click()
        self.page.locator(f"#tab-{segment}").click()
        return self.page.locator(f"#add-{segment}")

    def paste(self, text, chip=None):
        """Fill the segment that fits the text and press its action."""
        segment = self.segment_of(text)
        self.open_sheet(segment).fill(text)
        self.page.locator(f"#add-{segment}-go").click()

    def apply_plan(self, counts):
        for kind, count in counts.items():
            if self.page.locator("#plan.single").count():
                break  # one address is a sentence, not a legend
            expect(
                self.page.locator(f"#plan-counts .legend-button.{kind} b")
            ).to_have_text(str(count))
        self.page.locator("#apply").click()
        expect(self.page.locator("#plan")).to_be_hidden()

    def add_many(self, count=8):
        for key in ("at", "by", "dt", "dw", "ff", "fx", "he", "hs", "mb", "wd")[:count]:
            self.add_site(key, f"{key}.invalid")

    def redraw(self):
        """Draw the board again, as a search or a refresh does."""
        self.page.evaluate(
            "document.getElementById('search').dispatchEvent(new Event('input'))"
        )

    def add_site(self, key, host):
        self.assertIsNone(sites_setup.add_builtin_site(key, host))

    def sign_in_data(self, key):
        return Config(key.upper())

    # --- 1: empty first run, paste, apply, undo ----------------------------------------
    def test_first_run_paste_apply_and_undo(self):
        self.detected = [("dtfoo.invalid", {"key": "DT", "rows": 5})]
        self.start()
        self.open("/sites")
        expect(self.page.locator("#sites.first-run")).to_be_visible()
        self.paste("AT = at.invalid\nBY = by.invalid\ndtfoo.invalid", "Check 3 lines")
        self.apply_plan({"new": 3})
        self.assertEqual(
            ("at.invalid", "by.invalid", "dtfoo.invalid"),
            (hostname_of("at"), hostname_of("by"), hostname_of("dt")),
        )
        expect(self.page.locator("#undo-toast")).to_contain_text("Saved 3 sites")
        expect(self.page.locator("#working-list .row")).to_have_count(3)
        self.page.locator("#undo-toast button").click()
        self.eventually(
            lambda: not (hostname_of("at") or hostname_of("by") or hostname_of("dt")),
            "all three addresses cleared again",
        )
        expect(self.page.locator("#sites.first-run")).to_be_visible()

    # --- 2: list link --------------------------------------------------------------------
    def test_list_link_in_the_box(self):
        self.start()
        self.open("/sites")
        self.paste("https://lists.invalid/x", "Load list")
        self.apply_plan({"new": 2})
        self.assertEqual(["https://lists.invalid/x"], self.fed)
        self.assertEqual(
            ("at.invalid", "bytes.invalid"), (hostname_of("at"), hostname_of("by"))
        )

    # --- 3: a moved address keeps the login ----------------------------------------------
    def test_moved_address_keeps_the_login(self):
        self.add_site("dl", "dl.invalid")
        Config("DL").save("user", "synthetic-user")
        Config("DL").save("password", "synthetic-password")
        self.start()
        self.open("/sites")
        self.paste("DL = dl2.invalid", "Check 1 line")
        self.apply_plan({"moved": 1})
        self.assertEqual("dl2.invalid", hostname_of("dl"))
        self.assertEqual("synthetic-user", Config("DL").get("user"))
        self.assertEqual("synthetic-password", Config("DL").get("password"))
        expect(self.page.locator("#working-list .row")).to_have_count(1)

    # --- 4: needs you, sign in ------------------------------------------------------------
    def test_login_card_signs_in_and_leaves(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        card = self.page.locator("#need-DL")
        expect(card).to_contain_text("Login missing")
        card.locator("input[type=text]").fill("synthetic-user")
        card.locator("input[type=password]").fill("synthetic-password")
        card.locator("button[type=submit]").click()
        self.eventually(
            lambda: (
                Config("DL").get("user") == "synthetic-user"
                and Config("DL").get("password") == "synthetic-password"
            ),
            "credentials saved",
        )
        expect(card).to_have_count(0)
        expect(self.page.locator("#working-list .row")).to_have_count(1)
        self.assertEqual(["dl.invalid"], [hostname_of("dl")])

    def test_login_card_shows_a_failed_login(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        with patch.object(dl_session, "create_and_persist_session", return_value=False):
            card = self.page.locator("#need-DL")
            card.locator("input[type=text]").fill("synthetic-user")
            card.locator("input[type=password]").fill("wrong")
            card.locator("button[type=submit]").click()
            expect(card.locator(".form-note").first).to_contain_text(
                "Session check failed"
            )
        self.assertEqual("", Config("DL").get("user") or "")

    # --- 5: the site page -------------------------------------------------------------------
    def test_a_site_page_switches_to_every_other_added_site(self):
        # added out of order, and one site that is not added at all
        for key in ("by", "at", "dt"):
            self.add_site(key, f"{key}.invalid")
        self.start()
        picker = self.page.locator("#site-picker")
        jump = self.page.locator(".picker-jump")
        for width in (390, 1280):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.open("/sites/at")
            expect(picker.locator(".addr")).to_have_text(
                ["at.invalid", "by.invalid", "dt.invalid"]
            )
            expect(picker.locator("#site-count")).to_have_text("3")
            detail = self.page.locator("#detail").bounding_box()
            box = picker.bounding_box()
            if width == 390:
                # below the site, with a link to it at the top
                self.assertGreater(box["y"], detail["y"] + detail["height"])
                self.assertGreaterEqual(jump.bounding_box()["height"], 44)
                jump.click()
                expect(picker).to_be_in_viewport()
            else:
                self.assertGreater(box["x"], detail["x"] + detail["width"])
                expect(jump).to_be_hidden()
            for key in ("by", "dt"):
                link = picker.locator(f'a[href="/sites/{key}"]')
                self.assertGreaterEqual(link.bounding_box()["height"], 44)
                link.focus()
                self.page.keyboard.press("Enter")
                expect(self.page).to_have_url(f"{self.base}/sites/{key}")
                expect(picker.locator("[aria-current]")).to_contain_text(key.upper())
            overflow = "document.documentElement.scrollWidth - innerWidth"
            self.assertLessEqual(self.page.evaluate(overflow), 0)
        # the overview stays one step away, not the site before
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(f"{self.base}/sites")
        expect(self.page.locator("#site-AT")).to_be_visible()

    def test_a_long_site_list_opens_at_the_current_site(self):
        self.add_many(10)
        self.start()
        self.page.set_viewport_size({"width": 1280, "height": 500})
        self.open("/sites/wd")
        expect(self.page.locator("#site-picker [aria-current]")).to_be_in_viewport()

    def test_site_page_actions(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        expect(self.page.locator(".addr-title")).to_contain_text("at.invalid")
        self.open_part("address")
        self.page.locator("#address-form input").fill("atx.invalid")
        self.page.locator("#address-form button[type=submit]").click()
        self.eventually(lambda: hostname_of("at") == "atx.invalid", "address changed")
        expect(self.page.locator(".addr-title")).to_contain_text("atx.invalid")

        self.open_part("reader")
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator(".result")).to_have_text("Found 4 releases")
        # the page reloads after a test; leave only when that has finished
        self.page.wait_for_load_state("networkidle")
        self.assertEqual(("at", "atx.invalid"), self.trial.call_args.args[1:3])

        urls = dict(shipped_definition("at")["urls"])
        urls["search"] = "https://{host}/find?q={query}"
        save_override("at", {"urls": urls})
        self.assertIn("at", load_overrides())
        self.open("/sites/at")
        self.open_part("reader")
        self.page.get_by_role("button", name="Use the built-in reader…").click()
        # an app dialog asks, not the browser's confirm()
        self.page.locator("dialog.status-modal").get_by_role(
            "button", name="Use built-in reader"
        ).click()
        self.eventually(lambda: "at" not in load_overrides(), "override deleted")
        expect(
            self.page.get_by_role("button", name="Use the built-in reader…")
        ).to_have_count(0)

        self.remove_current_site()
        self.eventually(lambda: hostname_of("at") == "", "address cleared")

    # --- 6: custom sites --------------------------------------------------------------------
    def test_custom_site_share_switch_and_remove(self):
        saved = custom_sources.save_definition(new_definition())
        key = saved["key"]
        self.start()
        self.open(f"/sites/{key}")
        self.open_part("reader")
        self.page.get_by_role("button", name="Share", exact=True).click()
        expect(self.page.locator("#global-modal-content pre")).to_contain_text(
            "TEMPLATE = "
        )
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#global-modal-content pre")).to_have_count(0)

        self.page.get_by_role("button", name="Switch off").click()
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"] is False,
            "custom site switched off",
        )
        expect(self.page.locator(".switch-site")).to_have_text("Switch on")
        self.open("/sites")
        expect(self.page.locator("#off-list .row")).to_have_count(1)
        self.page.locator("#off-list .row-action").click()
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"] is True,
            "custom site switched on",
        )
        expect(self.page.locator("#working-list .row")).to_have_count(1)

        self.open(f"/sites/{key}")
        # the removed site's own page is gone from the backend
        self.expected_statuses.add(404)
        self.remove_current_site()
        self.eventually(lambda: key not in custom_sources.load_definitions(), "removed")
        # the page goes to the overview, which offers the Undo; Undo goes back to the site
        expect(self.page).to_have_url(f"{self.base}/sites")
        expect(self.page.locator("#undo-toast")).to_contain_text("Removed Synthetic")
        # leaving while the board loads aborts its request
        self.page.wait_for_load_state("networkidle")
        self.page.locator("#undo-toast button").click()
        self.eventually(lambda: key in custom_sources.load_definitions(), "restored")
        expect(self.page).to_have_url(f"{self.base}/sites/{key}")
        # an own site is titled by its name, its address beneath
        expect(self.page.locator(".addr-title")).to_have_text("Synthetic")
        expect(self.page.locator(".detail-name .addr")).to_have_text("source.invalid")
        self.problems = [p for p in self.problems if "Failed to load resource" not in p]

    def test_share_reports_what_blocks_it(self):
        key = custom_sources.save_definition(new_definition())["key"]
        self.start()
        with patch.object(
            custom_suggest, "verify_definition", lambda *_: ["The feed found nothing"]
        ):
            self.open(f"/sites/{key}")
            self.open_part("reader")
            self.page.get_by_role("button", name="Share", exact=True).click()
            expect(self.page.locator("#global-modal-content")).to_contain_text(
                "The feed found nothing"
            )

    # --- 7: supported sites --------------------------------------------------------------
    def test_a_supported_site_from_the_catalog_is_added_with_its_address(self):
        self.start()
        self.open("/sites")
        self.page.locator("#catalog-row").click()
        self.page.locator('.catalog-entry[data-key="AT"]').click()
        field = self.page.locator("#add-address")
        # the key is a badge outside the field; the field takes the hostname only
        expect(self.page.locator("#key-pick-badge")).to_have_text("AT")
        expect(self.page.locator("#add-address-label")).to_have_text("Address of AT")
        expect(field).to_have_value("")
        expect(field).to_be_focused()
        expect(self.page.locator("#add-address-go")).to_have_text("Add AT")
        self.page.keyboard.type("at.invalid")
        self.page.keyboard.press("Enter")
        expect(self.page.locator("#plan")).to_be_visible()
        self.page.locator("#apply").click()
        self.eventually(lambda: hostname_of("at") == "at.invalid", "address added")
        expect(self.page.locator("#working-list .row")).to_have_count(1)

    # --- 8: onboarding ---------------------------------------------------------------------
    def test_onboarding_list_login_and_continue(self):
        self.list_text = "DL = dl.invalid\nAT = at.invalid"
        self.start(setup=True)
        self.open("/")
        expect(self.page.locator("#finish")).to_be_disabled()
        self.paste("https://lists.invalid/x", "Load list")
        self.apply_plan({"new": 2})
        self.assertEqual("dl.invalid", hostname_of("dl"))
        card = self.page.locator("#need-DL")
        # the board reloads after Apply; a link followed before its card exists has nothing to focus
        expect(card).to_be_visible()
        # the setup checklist links to a site's login card by its key in any case
        self.open("/#login-dl")
        expect(card.locator("input[type=text]")).to_be_focused()
        card.locator("input[type=text]").fill("synthetic-user")
        card.locator("input[type=password]").fill("synthetic-password")
        card.locator("button[type=submit]").click()
        self.eventually(lambda: Config("DL").get("user") == "synthetic-user", "login")
        expect(card).to_have_count(0)
        # onboarding rows open the site page of the setup app
        self.page.locator("#working-list .row").first.click()
        expect(self.page.locator(".addr-title")).to_be_visible()
        self.page.locator(".crumb-up").click()
        expect(self.page.locator("#finish")).to_contain_text("Continue with 2 sites")
        self.page.locator("#finish").click()
        self.eventually(lambda: self.finish.call_count == 1, "finish-setup answered")
        self.page.wait_for_url(self.base + "/")

    def test_onboarding_needs_a_site_first(self):
        self.start(setup=True)
        self.open("/")
        response = self.page.request.post(
            self.base + "/api/sites/finish-setup",
            headers={"X-API-Key": "synthetic-api-key"},
            data={},
        )
        self.assertEqual(400, response.status)
        self.assertEqual("Add a site first.", response.json()["error"])
        self.assertEqual(0, self.finish.call_count)

    # --- more of the same wires ----------------------------------------------------------
    def test_plan_marks_unchanged_and_invalid_lines(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")
        self.paste(
            "AT = at.invalid\nZZ = zz.invalid\nBY = nope.invalid", "Check 3 lines"
        )
        for kind, count in {"unchanged": 1, "invalid": 2}.items():
            expect(
                self.page.locator(f"#plan-counts .legend-button.{kind} b")
            ).to_have_text(str(count))
        expect(self.page.locator("#apply")).to_be_disabled()
        self.page.locator("#plan-counts .legend-button.invalid").click()
        expect(self.page.locator("#plan-rows")).to_contain_text(
            "ZZ is not a known site"
        )
        self.assertEqual("at.invalid", hostname_of("at"))

    def test_site_page_of_a_site_not_added_yet(self):
        self.start()
        self.open("/sites/at")
        expect(self.page.locator(".addr-title")).to_have_text("Not added yet")
        self.page.locator(".address-form input").fill("at.invalid")
        self.page.get_by_role("button", name="Add its address").click()
        self.eventually(lambda: hostname_of("at") == "at.invalid", "address added")
        expect(self.page.locator(".addr-title")).to_contain_text("at.invalid")

    def test_recorded_problem_reaches_the_card_and_the_site_page(self):
        from quasarr.providers.hostname_issues import mark_hostname_issue

        self.add_site("at", "at.invalid")
        mark_hostname_issue("at", "feed", "synthetic failure")
        self.start()
        self.open("/sites")
        card = self.page.locator("#need-AT")
        expect(card).to_contain_text("Last feed failed: synthetic failure")
        card.locator(".need-head").click()
        expect(self.page.locator(".problem-text")).to_contain_text(
            "Last feed failed: synthetic failure"
        )
        expect(self.page.locator(".day-col")).to_have_count(7)
        expect(self.page.locator(".day-col .day.error")).to_have_count(1)

    # --- fix pass: partial failures, undo, drafts, stale answers ---------------------
    def failing_save(self, bad_key):
        original = sites_setup.add_builtin_site

        def save(key, hostname):
            return "Synthetic refusal" if key == bad_key else original(key, hostname)

        return patch.object(sites_setup, "add_builtin_site", save)

    def test_a_partial_apply_keeps_the_failed_rows_and_the_box(self):
        self.start()
        self.open("/sites")
        with self.failing_save("by"):
            self.paste("AT = at.invalid\nBY = by.invalid", "Check 2 lines")
            expect(self.page.locator("#plan-counts .legend-button.new b")).to_have_text(
                "2"
            )
            self.page.locator("#apply").click()
            expect(self.page.locator("#site-feedback")).to_contain_text("Not added: BY")
        expect(self.page.locator("#plan")).to_be_visible()
        expect(self.page.locator("#plan-rows")).to_contain_text("Synthetic refusal")
        expect(self.page.locator("#plan-counts .legend-button.failed b")).to_have_text(
            "1"
        )
        self.assertEqual(
            "AT = at.invalid\nBY = by.invalid",
            self.page.locator("#add-list").input_value(),
        )
        expect(self.page.locator("#undo-toast")).to_contain_text("Saved 1 site")
        self.assertEqual(("at.invalid", ""), (hostname_of("at"), hostname_of("by")))

    def test_an_undo_that_fails_says_so(self):
        self.start()
        self.open("/sites")
        self.paste("AT = at.invalid\nBY = by.invalid", "Check 2 lines")
        self.apply_plan({"new": 2})
        expect(self.page.locator("#undo-toast button")).to_be_visible()
        with patch.object(sites_setup, "_clear_builtin_address", lambda key: "boom"):
            self.page.locator("#undo-toast button").click()
            expect(self.page.locator("#site-feedback")).to_contain_text(
                "Could not undo: BY, AT"
            )
        self.assertEqual(
            ("at.invalid", "by.invalid"), (hostname_of("at"), hostname_of("by"))
        )
        expect(self.page.locator("#working-list .row")).to_have_count(2)

    def test_a_key_listed_twice_is_flagged(self):
        self.start()
        self.open("/sites")
        self.paste(
            "AT = at.invalid\nBY = by.invalid\nAT = ats.invalid", "Check 3 lines"
        )
        for kind, count in {"new": 2, "invalid": 1}.items():
            expect(
                self.page.locator(f"#plan-counts .legend-button.{kind} b")
            ).to_have_text(str(count))
        self.page.locator("#plan-counts .legend-button.invalid").click()
        expect(self.page.locator("#plan-rows")).to_contain_text("Listed twice")

    def test_an_unnamed_host_that_matches_a_planned_key_needs_you(self):
        self.detected = [("dtfoo.invalid", {"key": "DT", "rows": 5})]
        self.start()
        self.open("/sites")
        self.paste("DT = dt.invalid\ndtfoo.invalid", "Check 2 lines")
        expect(self.page.locator("#plan-counts .legend-button.need b")).to_have_text(
            "1"
        )
        expect(self.page.locator("#plan-rows")).to_contain_text(
            "Also matches DT, already in this list"
        )
        self.page.locator("#apply").click()
        # the plan folds into its strip while the leftover still needs the user
        expect(self.page.locator("#plan-strip")).to_contain_text(
            "dtfoo.invalid isn’t recognised yet"
        )
        self.eventually(
            lambda: hostname_of("dt") == "dt.invalid", "the named line applied"
        )
        # the line that matched the same key was never sent
        self.assertEqual("dt.invalid", hostname_of("dt"))

    def test_undo_restores_the_previous_address_exactly(self):
        Config("Hostnames").save("at", "www.at.invalid")
        self.start()
        self.open("/sites")
        self.paste("AT = ats.invalid", "Check 1 line")
        self.apply_plan({"moved": 1})
        self.assertEqual("ats.invalid", hostname_of("at"))
        self.page.locator("#undo-toast button").click()
        self.eventually(
            lambda: hostname_of("at") == "www.at.invalid", "exact address restored"
        )

    def test_removing_a_modified_built_in_keeps_its_changes(self):
        self.add_site("at", "at.invalid")
        urls = dict(shipped_definition("at")["urls"])
        urls["search"] = "https://{host}/find?q={query}"
        save_override("at", {"urls": urls})
        self.start()
        self.open("/sites/at")
        self.remove_current_site()
        self.eventually(lambda: hostname_of("at") == "", "address cleared")
        self.assertIn("at", load_overrides())
        expect(self.page).to_have_url(f"{self.base}/sites")
        expect(self.page.locator("#undo-toast")).to_contain_text("Removed AT")

    def test_the_address_form_of_a_card_survives_a_board_refresh(self):
        from quasarr.providers.hostname_issues import mark_hostname_issue

        self.add_site("at", "at.invalid")
        mark_hostname_issue("at", "feed", "synthetic failure")
        self.start()
        self.open("/sites")
        card = self.page.locator("#need-AT")
        card.get_by_role("button", name="Change address").click()
        field = card.locator(".address-form input")
        field.fill("draft.invalid")
        self.redraw()
        expect(card.locator(".address-form")).to_be_visible()
        expect(card.locator(".address-form input")).to_have_value("draft.invalid")

    def test_login_hash_focuses_once_and_leaves_the_address_clean(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites/dl#login")
        field = self.page.locator("#login-form input[type=text]")
        expect(field).to_be_focused()
        self.assertFalse(self.page.url.endswith("#login"))
        field.fill("synthetic-user")
        self.page.locator("#login-form input[type=password]").fill("synthetic-password")
        self.page.locator("#login-form button[type=submit]").click()
        self.eventually(
            lambda: Config("DL").get("user") == "synthetic-user", "login saved"
        )
        expect(self.page.locator("#login-form")).to_be_hidden()
        self.assertEqual(0, self.page.locator(".part.login :focus").count())

    def test_a_late_check_does_not_outlive_its_undo(self):
        self.add_site("at", "at.invalid")
        calls = []

        def slow(*_args):
            calls.append(1)
            time.sleep(1.5)
            return 4

        self.trial.side_effect = slow
        self.start()
        self.open("/sites")
        self.paste("AT = ats.invalid", "Check 1 line")
        self.apply_plan({"moved": 1})
        self.eventually(lambda: calls, "the check started")
        self.page.locator("#undo-toast button").click()
        self.eventually(lambda: hostname_of("at") == "at.invalid", "undone")
        self.page.wait_for_timeout(2500)
        expect(self.page.locator("#site-AT")).not_to_contain_text("4 releases")

    def test_a_failing_first_load_is_not_a_first_run(self):
        self.expected_statuses.add(500)
        self.page.route(
            "**/api/sites", lambda r: r.fulfill(status=500, json={"success": False})
        )
        self.start()
        self.open("/sites")
        expect(self.page.locator("#site-feedback [role=alert]")).to_contain_text(
            "Could not load sites"
        )
        expect(self.page.locator("#sites.first-run")).to_have_count(0)
        expect(self.page.locator("#hero")).to_be_hidden()
        self.page.unroute("**/api/sites")
        self.page.get_by_role("button", name="Try Again").click()
        expect(self.page.locator("#sites.first-run")).to_be_visible()
        self.problems = [p for p in self.problems if "Failed to load resource" not in p]

    def test_continue_stays_disabled_while_it_runs(self):
        self.add_site("at", "at.invalid")
        self.finish.side_effect = lambda: time.sleep(1.2)
        self.start(setup=True)
        self.open("/")
        self.page.locator("#finish").click()
        expect(self.page.locator("#finish")).to_be_disabled()
        self.redraw()
        self.redraw()
        expect(self.page.locator("#finish")).to_be_disabled()

    def test_the_table_spans_the_wide_page_and_a_row_opens_the_site_page(self):
        self.add_site("at", "at.invalid")
        self.start()
        for width in (1280, 1440):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.open("/sites")
            expect(self.page.locator("#site-AT")).to_be_visible()
            expect(self.page.locator(".board-head, #detail-pane")).to_have_count(0)
            self.page.locator("#site-AT").click()
            expect(self.page).to_have_url(re.compile("/sites/at$"))
            expect(self.page.locator(".hero-text strong")).to_be_visible()
            self.page.wait_for_load_state("networkidle")
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(re.compile("/sites$"))

    def test_a_site_with_no_problems_says_so_and_parts_stay_labelled_open(self):
        from quasarr.providers.hostname_issues import record_configured_hostnames

        self.add_site("at", "at.invalid")
        record_configured_hostnames()
        self.start()
        self.open("/sites/at")
        expect(self.page.locator(".summary-sentence")).to_have_text(
            "No problems recorded this week"
        )
        heads = self.page.locator(".part-head")
        for index in range(heads.count()):
            self.assertEqual("true", heads.nth(index).get_attribute("aria-expanded"))

    def test_the_undo_stays_while_the_pointer_is_on_it(self):
        self.page.clock.install()
        self.start()
        self.open("/sites")
        self.paste("AT = at.invalid", "Check 1 line")
        self.apply_plan({"new": 1})
        toast = self.page.locator("#undo-toast")
        expect(toast).to_be_visible()
        toast.hover()
        self.page.clock.run_for(12000)
        expect(toast).to_be_visible()
        self.page.mouse.move(5, 5)
        # the Undo also holds the keyboard focus that Apply gave it
        self.page.locator("#undo-toast button").blur()
        self.page.clock.run_for(12000)
        expect(toast).to_be_hidden()

    def test_the_apply_route_refuses_a_sites_value_that_is_not_a_list(self):
        self.start()
        self.open("/sites")
        self.expected_statuses.add(400)
        response = self.page.request.post(
            self.base + "/api/sites/apply",
            headers={"X-API-Key": "synthetic-api-key"},
            data={"sites": "x"},
        )
        self.assertEqual(400, response.status)
        self.assertEqual("sites must be a list", response.json()["error"])

    # --- fix pass 2 ------------------------------------------------------------------
    def german(self):
        return json.loads(
            (
                Path(__file__).resolve().parent.parent
                / "quasarr/web/static/i18n/de.json"
            ).read_text("utf-8")
        )

    def test_a_sign_in_in_flight_survives_a_board_refresh(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        card = self.page.locator("#need-DL")
        card.locator("input[type=text]").fill("synthetic-user")
        card.locator("input[type=password]").fill("wrong")
        slow = lambda *_: (time.sleep(1.5), False)[1]  # noqa: E731
        with patch.object(dl_session, "create_and_persist_session", side_effect=slow):
            card.locator("button[type=submit]").click()
            self.redraw()
            self.redraw()
            expect(self.page.locator("#need-DL button[type=submit]")).to_be_disabled()
            expect(
                self.page.locator("#need-DL .login-form .form-note")
            ).to_contain_text("Session check failed")
        expect(self.page.locator("#need-DL button[type=submit]")).to_be_enabled()

    def test_undo_stays_reachable_over_the_phone_plan_sheet(self):
        self.add_site("dt", "dt.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        with self.failing_save("by"):
            self.paste("AT = at.invalid\nBY = by.invalid", "Check 2 lines")
            self.page.locator("#apply").click()
            expect(self.page.locator("#undo-toast")).to_contain_text("Saved 1 site")
        expect(self.page.locator("#plan")).to_be_visible()
        self.page.locator("#undo-toast button").click()
        self.eventually(lambda: hostname_of("at") == "", "undone from over the sheet")

    def test_the_sites_page_speaks_german_everywhere(self):
        de = self.german()
        self.add_many(8)
        self.start()
        self.open("/sites")
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator("#add-button")).to_have_text(de["Add sites"])
        expect(self.page.locator("#search")).to_have_attribute(
            "placeholder", de["Search sites"]
        )
        expect(self.page.locator("#catalog-title")).to_have_text(
            de["{count} more supported sites"].replace("{count}", "14")
        )
        expect(self.page.locator("#working-list .row .offers").first).to_contain_text(
            de["Movies"]
        )
        self.page.locator("#add-button").click()
        for segment, text in (("address", "Address"), ("list", "List")):
            expect(self.page.locator(f"#tab-{segment}")).to_have_text(de[text])
        self.page.locator("#tab-list").click()
        expect(self.page.locator("#add-list")).to_have_attribute(
            "placeholder", "AB = ab.invalid"
        )
        self.paste(
            "MB = mb.invalid\nMB = mbs.invalid",
            None,
        )
        self.page.locator("#plan-counts .legend-button.invalid").click()
        expect(self.page.locator("#plan-rows")).to_contain_text(de["Listed twice"])
        self.page.select_option("#ui-language", "en")
        expect(self.page.locator("#add-button")).to_have_text("Add sites")

    def test_phone_sheets_open_inside_the_screen(self):
        self.add_site("dt", "dt.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        self.assertGreaterEqual(self.page.locator("#add-sheet").bounding_box()["x"], 0)
        self.paste("AT = ats.invalid", "Check 1 line")
        expect(self.page.locator("#plan")).to_be_visible()
        self.assertGreaterEqual(self.page.locator("#plan").bounding_box()["x"], 0)

    def test_focus_follows_apply_and_undo(self):
        self.start()
        self.open("/sites")
        self.paste("AT = at.invalid", "Check 1 line")
        self.page.locator("#apply").click()
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#add-address")).to_be_focused()

    def test_focus_after_undo_goes_to_the_add_button(self):
        self.add_site("dt", "dt.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        self.paste("AT = at.invalid", "Check 1 line")
        self.page.locator("#apply").click()
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#add-button")).to_be_focused()

    def test_continue_ignores_a_switched_off_site(self):
        saved = custom_sources.save_definition({**new_definition(), "enabled": False})
        self.assertFalse(saved["enabled"])
        self.start(setup=True)
        self.open("/")
        expect(self.page.locator("#off-list .row")).to_have_count(1)
        expect(self.page.locator("#finish")).to_be_disabled()
        expect(self.page.locator("#finish-why")).to_be_visible()
        self.add_site("at", "at.invalid")
        self.open("/")
        expect(self.page.locator("#finish")).to_be_enabled()
        expect(self.page.locator("#finish")).to_have_text("Continue with 1 site")

    def test_the_board_can_be_searched_by_address(self):
        self.add_many(8)
        self.start()
        self.open("/sites")
        expect(self.page.locator("#working-list .row")).to_have_count(8)
        self.page.locator("#search").fill("dt.invalid")
        expect(self.page.locator("#working-list .row")).to_have_count(1)
        self.page.locator("#search").fill("")
        expect(self.page.locator("#working-list .row")).to_have_count(8)

    def test_one_release_is_singular(self):
        self.add_site("at", "at.invalid")
        self.trial.return_value = 1
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator(".result")).to_have_text("Found 1 release")

    # --- 9: redirects and the overview's login links ---------------------------------------
    def test_redirects(self):
        key = custom_sources.save_definition(new_definition())["key"]
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")

        def location(path):
            response = self.page.request.get(self.base + path, max_redirects=0)
            return response.status, response.headers.get("location")

        for path, target in (
            ("/hostnames", "/sites"),
            ("/sites/at/reader", "/sites/edit/at"),
            (f"/sites/{key}/reader", f"/sources/custom/{key}"),
            (
                "/sites/new/reader?address=x.invalid",
                "/sources/custom?hostname=x.invalid",
            ),
            ("/sites/new/reader", "/sources/custom"),
        ):
            status, found = location(path)
            self.assertIn(status, (302, 303), path)
            self.assertTrue(str(found).endswith(target), (path, found))
        self.expected_statuses.add(404)
        self.assertEqual(404, location("/sites/zz/reader")[0])
        self.assertEqual(404, location("/sites/zz")[0])
        self.problems = [p for p in self.problems if "HTTP 404" not in p]

    # --- fix pass 3 -------------------------------------------------------------------
    def inert_count(self):
        return self.page.evaluate("document.querySelectorAll('[inert]').length")

    def test_a_phone_sheet_and_plan_leave_nothing_inert_on_a_desktop(self):
        self.add_site("dt", "dt.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        self.paste("AT = at.invalid\nBY = by.invalid", "Check 2 lines")
        expect(self.page.locator("#plan")).to_be_visible()
        self.assertGreater(self.inert_count(), 0)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.eventually(lambda: self.inert_count() == 0, "nothing inert on a desktop")
        expect(self.page.locator("#plan")).to_be_visible()
        self.page.locator("#site-DT").click()
        expect(self.page).to_have_url(re.compile("/sites/dt$"))

    def test_the_undo_stays_while_it_has_the_focus(self):
        self.page.clock.install()
        self.start()
        self.open("/sites")
        self.paste("AT = at.invalid", "Check 1 line")
        self.apply_plan({"new": 1})
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.clock.run_for(15000)
        expect(self.page.locator("#undo-toast")).to_be_visible()
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.locator("#undo-toast button").blur()
        self.page.clock.run_for(15000)
        expect(self.page.locator("#undo-toast")).to_be_hidden()

    def test_undo_over_the_phone_plan_sheet_focuses_the_plan(self):
        self.add_site("dt", "dt.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        with self.failing_save("by"):
            self.paste("AT = at.invalid\nBY = by.invalid", "Check 2 lines")
            self.page.locator("#apply").click()
            expect(self.page.locator("#undo-toast")).to_contain_text("Saved 1 site")
        self.page.locator("#undo-toast button").click()
        self.eventually(lambda: hostname_of("at") == "", "undone")
        self.eventually(
            lambda: self.page.evaluate(
                "document.getElementById('plan').contains(document.activeElement)"
            ),
            "focus inside the plan",
        )

    def test_german_has_no_english_server_sentences(self):
        from quasarr.providers.hostname_issues import mark_hostname_issue

        de = self.german()
        self.add_site("at", "at.invalid")
        self.add_site("dl", "dl.invalid")
        mark_hostname_issue("at", "feed", "synthetic failure")
        self.start()
        self.open("/sites")
        self.page.select_option("#ui-language", "de")
        sentence = (
            de["Last {operation} failed: {error}"]
            .replace("{operation}", de["feed"])
            .replace("{error}", "synthetic failure")
        )
        expect(self.page.locator("#need-AT .consequence")).to_have_text(sentence)
        self.paste("ZZ = zz.invalid")
        expect(self.page.locator("#plan-rows")).to_contain_text(
            de["{key} is not a known site"].replace("{key}", "ZZ")
        )
        self.assertNotIn(
            "known site",
            de["{key} is not a known site"]
            .replace("{key}", "ZZ")
            .replace("keine bekannte", ""),
        )
        self.open("/sites/at")
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator(".status-detail")).to_have_text(sentence)
        expect(self.page.locator(".problem-text")).to_contain_text(sentence)
        self.open("/sites/dl")
        self.page.select_option("#ui-language", "de")
        self.assertEqual("Zugangsdaten", de["Account login"])
        expect(self.page.locator(".row[data-row=login] .row-label")).to_have_text(
            "Zugangsdaten"
        )

    def test_part_titles_never_break_inside_a_word(self):
        self.add_site("dl", "dl.invalid")
        self.page.set_viewport_size({"width": 1440, "height": 900})
        self.start()
        self.open("/sites/dl")
        for language in LANGUAGES:
            self.page.select_option("#ui-language", language)
            for title in self.page.locator(".part-head strong").all():
                lines = title.evaluate("node => node.getClientRects().length")
                self.assertEqual(1, lines, (language, title.inner_text()))
                self.assertEqual(
                    "nowrap", title.evaluate("n => getComputedStyle(n).whiteSpace")
                )

    def test_the_site_page_headline_uses_the_text_colour(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        expect(self.page.locator(".hero-text strong")).to_be_visible()
        colours = self.page.evaluate(
            """() => {
              const probe = document.createElement('i');
              probe.style.color = 'var(--fg-color)';
              document.body.append(probe);
              const fg = getComputedStyle(probe).color;
              const head = getComputedStyle(document.querySelector('.hero-text strong')).color;
              return [fg, head];
            }"""
        )
        self.assertEqual(colours[0], colours[1])

    def test_a_key_without_an_address_is_one_invalid_line(self):
        self.start()
        self.open("/sites")
        self.paste("AB = ", "Check 1 line")
        # one line is a sentence, not a bar and a legend
        expect(self.page.locator("#plan-counts")).to_be_hidden()
        expect(self.page.locator("#plan-rows .plan-row")).to_have_count(1)
        expect(self.page.locator("#plan-rows")).to_contain_text("No address after AB =")
        expect(self.page.locator("#apply")).to_be_disabled()

    def test_german_names_one_term_per_state(self):
        de = self.german()
        self.add_site("at", "at.invalid")
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        self.page.select_option("#ui-language", "de")
        working = de["Working"]
        expect(self.page.locator("#working-title")).to_contain_text(working)
        needs = de["Needs you"]
        expect(self.page.locator("#needs-title")).to_contain_text(needs)
        self.open("/sites/at")
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator(".hero strong")).to_have_text(working)

    def test_facet_filters_look_like_chips(self):
        self.add_many(8)
        self.start()
        self.open("/sites")
        expect(self.page.locator("#facets")).to_be_hidden()
        self.page.locator("#filter-button").click()
        facet = self.page.locator(".facet-button").first
        style = facet.evaluate(
            "n => { const s = getComputedStyle(n); return [s.borderTopWidth, s.borderTopStyle, parseFloat(s.borderTopLeftRadius) > 20] }"
        )
        self.assertEqual(["1px", "solid", True], style)
        facet.click()
        pressed = self.page.locator(".facet-button[aria-pressed=true]").first
        self.assertEqual(
            '"\u2713"', pressed.evaluate("n => getComputedStyle(n, '::before').content")
        )
        expect(self.page.locator("#filter-count")).to_have_text("1")

    def test_the_failure_sentence_follows_each_language_change(self):
        from quasarr.providers.hostname_issues import mark_hostname_issue

        self.add_site("at", "at.invalid")
        mark_hostname_issue("at", "feed", "synthetic failure")
        self.start()
        self.open("/sites")
        for language in LANGUAGES:
            catalog = json.loads(
                (
                    Path(__file__).resolve().parent.parent
                    / f"quasarr/web/static/i18n/{language}.json"
                ).read_text("utf-8")
            )
            self.page.select_option("#ui-language", language)
            sentence = (
                catalog["Last {operation} failed: {error}"]
                .replace("{operation}", catalog["feed"])
                .replace("{error}", "synthetic failure")
            )
            expect(self.page.locator("#need-AT .consequence")).to_have_text(sentence)

    def test_built_fields_follow_a_language_change(self):
        de, fr = (
            self.german(),
            json.loads(
                (
                    Path(__file__).resolve().parent.parent
                    / "quasarr/web/static/i18n/fr.json"
                ).read_text("utf-8")
            ),
        )
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        field = self.page.locator("#need-DL input[type=text]")
        label = self.page.locator("#need-DL .field-label").first
        self.page.select_option("#ui-language", "de")
        expect(label).to_have_text(de["Username"])
        self.page.select_option("#ui-language", "fr")
        expect(label).to_have_text(fr["Username"])
        expect(field).to_have_attribute(
            "aria-label", fr["{name} username"].replace("{name}", "DL")
        )

    def test_built_labels_and_titles_follow_a_language_change(self):
        de = self.german()
        self.add_site("dl", "dl.invalid")
        self.start()

        def one_fine_day(route):
            data = route.fetch().json()
            data["days"][-1]["state"] = "ok"
            route.fulfill(json=data)

        # without any activity the squares are not drawn at all
        self.page.route("**/api/sites/dl/detail", one_fine_day)
        self.open("/sites/dl")
        days = self.page.locator(".days")
        self.page.select_option("#ui-language", "de")
        expect(days).to_have_attribute(
            "aria-label",
            de["Last 7 days: {fine} fine, {slow} slow, {failed} failed"]
            .replace("{fine}", "1")
            .replace("{slow}", "0")
            .replace("{failed}", "0"),
        )
        self.page.select_option("#ui-language", "en")
        expect(days).to_have_attribute(
            "aria-label", "Last 7 days: 1 fine, 0 slow, 0 failed"
        )

    def test_a_refused_address_follows_a_language_change(self):
        de = self.german()
        self.start()
        self.open("/sites")
        self.paste("AT = zz.invalid", "Check 1 line")
        row = self.page.locator("#plan-rows .plan-row")
        expect(row).to_have_text(
            re.compile('"zz.invalid" does not contain both letters of "[^"]+"')
        )
        shorthand = re.search(r'of "([^"]+)"', row.inner_text()).group(1)
        self.page.select_option("#ui-language", "de")
        expect(row).to_contain_text(
            de['"{domain}" does not contain both letters of "{shorthand}"']
            .replace("{domain}", "zz.invalid")
            .replace("{shorthand}", shorthand)
        )

    def test_overview_says_a_site_needs_you_once_on_the_sites_tile(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/")
        # no second banner on top of the tile
        expect(self.page.locator("#tile-sites")).to_contain_text("needs you")
        expect(self.page.locator("#site-requirements")).to_have_count(0)
        # leaving while the overview's status poll is in flight aborts it
        self.page.wait_for_load_state("networkidle")
        self.page.locator("#tile-sites").click()
        self.page.wait_for_url(self.base + "/sites")
        self.assertTrue(DataBase("skip_login").retrieve("dl") is None)

    # --- round 4 -----------------------------------------------------------------------
    def configured_today(self):
        from quasarr.providers.statistics import StatsHelper

        history = StatsHelper(shared_state).get_history(record=False)
        return history["configured"][-1] or []

    def test_a_custom_site_saved_today_is_recorded_today(self):
        self.start()
        self.open("/sites")
        headers = {"X-API-Key": "synthetic-api-key"}
        saved = self.page.request.post(
            self.base + "/api/custom-sources", headers=headers, data=new_definition()
        )
        key = saved.json()["source"]["key"]
        self.assertIn(key.upper(), self.configured_today())
        deleted = self.page.request.delete(
            self.base + f"/api/custom-sources/{key}", headers=headers
        )
        self.assertTrue(deleted.json()["success"])

    def test_a_shared_reader_pasted_on_the_board_arrives_in_the_import_dialog(self):
        share = "# Shared reader\nTEMPLATE = {\n    'name': 'Synthetic',\n}\n"
        self.start()
        self.open("/sites")
        self.page.wait_for_load_state("networkidle")
        self.open_sheet("list").fill(share)
        expect(self.page.locator("#add-list-go")).to_have_text("Open in editor")
        self.page.locator("#add-list-go").click()
        self.page.wait_for_url(self.base + "/sources/custom")
        expect(self.page.locator("#w-import")).to_have_value(share)
        expect(self.page.locator("#w-import")).to_be_visible()
        # nothing was planned or fetched on the way
        self.assertEqual([], self.fed)
        self.assertEqual([], self.fetched)
        self.assertIsNone(
            self.page.evaluate("sessionStorage.getItem('quasarr-import-text')")
        )

    def test_test_now_on_the_site_page_settles_the_failure(self):
        from quasarr.providers.hostname_issues import mark_hostname_issue

        self.add_site("at", "at.invalid")
        mark_hostname_issue("at", "feed", "synthetic failure")
        self.start()
        self.open("/sites/at")
        expect(self.page.locator(".hero-text strong")).to_have_text("Not working")
        self.open_part("reader")
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator(".hero-text strong")).to_have_text("Working")
        expect(self.page.locator(".result")).to_have_text("Found 4 releases")

    def test_test_now_waits_for_the_login_and_says_why(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites/dl")
        self.open_part("reader")
        # nothing to test yet: the status line says why and the button is not there
        expect(self.page.get_by_role("button", name="Test now")).to_have_count(0)
        expect(self.page.locator(".hero strong")).to_have_text(
            "Login missing · searches skip DL"
        )
        self.assertEqual(0, self.trial.call_count)

    def test_the_starting_button_follows_the_language(self):
        de = self.german()
        self.add_site("at", "at.invalid")
        self.start(setup=True)
        self.open("/")
        self.page.locator("#finish").click()
        expect(self.page.locator("#finish")).to_have_text("Quasarr is starting…")
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator("#finish")).to_have_text(de["Quasarr is starting…"])

    def test_a_disabled_apply_hands_the_focus_to_the_phone_sheet_close(self):
        self.add_site("dt", "dt.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        self.paste("ZZ = zz.invalid", "Check 1 line")
        expect(self.page.locator("#plan")).to_be_visible()
        expect(self.page.locator("#apply")).to_be_disabled()
        expect(self.page.locator("#plan-close")).to_be_focused()

    def test_the_switch_on_button_stays_off_the_address_on_a_tablet(self):
        key = custom_sources.save_definition({**new_definition(), "enabled": False})[
            "key"
        ]
        self.page.set_viewport_size({"width": 720, "height": 900})
        self.start()
        self.open("/sites")
        width = self.page.evaluate("document.getElementById('sites').clientWidth")
        self.assertTrue(600 <= width <= 879, width)
        button = self.page.locator("#off-list .row-action")
        expect(button).to_be_visible()
        address = self.page.locator("#off-list .row .c-addr")
        a, b = button.bounding_box(), address.bounding_box()
        overlap = (
            a["x"] < b["x"] + b["width"]
            and b["x"] < a["x"] + a["width"]
            and a["y"] < b["y"] + b["height"]
            and b["y"] < a["y"] + a["height"]
        )
        self.assertFalse(overlap, (a, b, key))

    def test_a_list_with_a_repeated_address_lists_it_as_invalid(self):
        self.start()
        self.open("/sites")
        self.paste("AT = at.invalid\nAT = at.invalid", "Check 2 lines")
        expect(self.page.locator("#plan-counts .legend-button.new b")).to_have_text("1")
        legend = self.page.locator("#plan-counts .legend-button.invalid")
        expect(legend.locator("b")).to_have_text("1")
        legend.click()
        expect(self.page.locator("#plan-rows")).to_contain_text("Listed twice")

    def test_a_list_link_shows_the_addresses_it_could_not_use(self):
        self.list_text = "AT = at.invalid\nBY = nomatch.invalid"
        self.start()
        self.open("/sites")
        self.paste("https://lists.invalid/x", "Load list")
        expect(self.page.locator("#plan-counts .legend-button.new b")).to_have_text("1")
        legend = self.page.locator("#plan-counts .legend-button.invalid")
        expect(legend.locator("b")).to_have_text("1")
        legend.click()
        rows = self.page.locator("#plan-rows")
        expect(rows).to_contain_text("nomatch.invalid")
        expect(rows).to_contain_text("does not contain both letters")

    def test_the_language_filter_is_sorted_by_the_names_shown(self):
        self.add_many(8)
        self.start()
        self.open("/sites")
        self.page.select_option("#ui-language", "de")
        self.page.locator("#filter-button").click()
        buttons = self.page.locator('.facet-button[data-facet="lang"]')
        expect(buttons.first).to_be_visible()
        shown = buttons.all_inner_texts()
        self.assertGreater(len(shown), 1)
        self.assertEqual(sorted(shown, key=str.casefold), shown)

    # --- round 5 -----------------------------------------------------------------------
    def test_test_now_keeps_the_open_row_the_result_and_the_focus(self):
        self.add_site("at", "at.invalid")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites/at")
        self.page.locator(".row[data-row=address]").click()
        button = self.page.get_by_role("button", name="Test now")
        button.click()
        expect(self.page.locator("#sites-live")).to_have_text("AT: Found 4 releases")
        self.page.wait_for_load_state("networkidle")
        expect(self.page.locator("#panel-address")).to_be_visible()
        expect(self.page.locator(".result")).to_have_text("Found 4 releases")

    def test_test_now_keeps_the_focus_on_a_wide_page(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator(".result")).to_have_text("Found 4 releases")
        self.page.wait_for_load_state("networkidle")
        expect(self.page.get_by_role("button", name="Test now")).to_be_focused()

    def test_a_list_with_a_comment_is_a_list_not_a_reader(self):
        self.start()
        self.open("/sites")
        self.paste("# my sites\nat = at.invalid", "Check 2 lines")
        expect(self.page.locator("#plan")).to_be_visible()
        self.assertEqual(self.base + "/sites", self.page.url)
        self.apply_plan({"new": 1})
        self.assertEqual("at.invalid", hostname_of("at"))

    def test_a_config_style_list_plans_without_junk_lines(self):
        self.start()
        self.open("/sites")
        self.paste("[Hostnames]\n# comment\nat = at.invalid", "Check 3 lines")
        self.apply_plan({"new": 1})
        expect(self.page.locator("#plan-counts .legend-button.invalid")).to_have_count(
            0
        )
        self.assertEqual("at.invalid", hostname_of("at"))

    def test_a_list_link_of_only_refused_addresses_lists_each_one(self):
        self.list_text = "AT = zz.invalid\nBY = nodot"
        self.start()
        self.open("/sites")
        self.paste("https://lists.invalid/x", "Load list")
        legend = self.page.locator("#plan-counts .legend-button.invalid")
        expect(legend.locator("b")).to_have_text("2")
        legend.click()
        expect(self.page.locator("#plan-rows")).to_contain_text("zz.invalid")

    def test_the_switch_on_button_stays_off_a_long_address_on_a_phone(self):
        definition = {
            **new_definition(),
            "hostname": "a-very-long-address-for-a-synthetic-site.example.invalid",
            "enabled": False,
        }
        custom_sources.save_definition(definition)
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites")
        button = self.page.locator("#off-list .row-action")
        expect(button).to_be_visible()
        a = button.bounding_box()
        b = self.page.locator("#off-list .row .c-addr").bounding_box()
        overlap = (
            a["x"] < b["x"] + b["width"]
            and b["x"] < a["x"] + a["width"]
            and a["y"] < b["y"] + b["height"]
            and b["y"] < a["y"] + a["height"]
        )
        self.assertFalse(overlap, (a, b))

    # --- round 6 -----------------------------------------------------------------------
    def assert_apart(self, first, second):
        a, b = first.bounding_box(), second.bounding_box()
        overlap = (
            a["x"] < b["x"] + b["width"]
            and b["x"] < a["x"] + a["width"]
            and a["y"] < b["y"] + b["height"]
            and b["y"] < a["y"] + a["height"]
        )
        self.assertFalse(overlap, (a, b))

    def test_switching_a_site_off_and_on_keeps_the_keyboard_focus(self):
        key = custom_sources.save_definition(new_definition())["key"]
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.start()
        self.open(f"/sites/{key}")
        button = self.page.locator(".switch-site")
        button.focus()
        self.page.keyboard.press("Enter")
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"] is False,
            "switched off",
        )
        expect(button).to_have_text("Switch on")
        # a keyboard action puts the focus on the toast's Undo; Undo gives it back to the row
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.keyboard.press("Enter")
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"], "undone"
        )
        expect(button).to_have_text("Switch off")
        expect(button).to_be_focused()
        self.page.keyboard.press("Enter")
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"] is False,
            "switched off again",
        )

    def test_a_slow_test_leaves_the_focus_in_the_address_form(self):
        self.add_site("at", "at.invalid")
        self.trial.side_effect = lambda *_: (time.sleep(1.2), 4)[1]
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Test now").click()
        self.page.locator(".row[data-row=address]").click()
        field = self.page.locator("#address-form input")
        self.page.keyboard.type("abc")
        expect(self.page.locator("#sites-live")).to_have_text("AT: Found 4 releases")
        self.page.wait_for_load_state("networkidle")
        expect(field).to_be_visible()
        expect(field).to_have_value("abc")
        expect(field).to_be_focused()
        # Escape leaves the row without saving what was typed
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#panel-address")).to_be_hidden()
        expect(self.page.locator(".row[data-row=address]")).to_be_focused()

    def test_a_row_opened_by_the_login_link_survives_a_redraw(self):
        self.add_site("dl", "dl.invalid")
        Config("DL").save("user", "synthetic-user")
        Config("DL").save("password", "synthetic-password")
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start()
        self.open("/sites/dl#login")
        expect(self.page.locator("#panel-login")).to_be_visible()
        expect(self.page.locator("#login-form")).to_be_visible()
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator("#sites-live")).to_have_text("DL: Found 4 releases")
        self.page.wait_for_load_state("networkidle")
        expect(self.page.locator("#panel-login")).to_be_visible()
        expect(self.page.locator("#login-form")).to_be_visible()

    def test_the_announcement_region_exists_before_any_answer(self):
        self.add_site("at", "at.invalid")
        self.start()
        for path in ("/sites", "/sites/at"):
            self.open(path)
            expect(self.page.locator("#sites-live")).to_have_count(1)
        self.start(setup=True)
        self.open("/")
        expect(self.page.locator("#sites-live")).to_have_count(1)

    def test_a_repeated_answer_is_announced_again(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.evaluate(
            """() => {
              window.__live = [];
              const live = document.getElementById('sites-live');
              new MutationObserver(() => window.__live.push(live.textContent))
                .observe(live, {childList: true, characterData: true, subtree: true});
            }"""
        )
        button = self.page.get_by_role("button", name="Test now")
        for heard_so_far in (1, 2):
            button.click()
            self.page.wait_for_function(
                "n => window.__live.filter(t => t === 'AT: Found 4 releases').length >= n",
                arg=heard_so_far,
            )
            self.page.wait_for_load_state("networkidle")
            expect(button).to_be_enabled()
        heard = self.page.evaluate(
            "window.__live.filter(t => t === 'AT: Found 4 releases').length"
        )
        self.assertEqual(2, heard, self.page.evaluate("window.__live"))

    def test_a_language_switch_does_not_rewrite_the_announcement(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Test now").click()
        live = self.page.locator("#sites-live")
        expect(live).to_have_text("AT: Found 4 releases")
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator(".result")).to_have_text(
            self.german()["Found {count} releases"].replace("{count}", "4")
        )
        expect(live).to_have_text("AT: Found 4 releases")

    # --- round 7: one page per site ------------------------------------------------------
    def test_the_switch_on_button_stays_off_the_row_at_every_width(self):
        custom_sources.save_definition({**new_definition(), "enabled": False})
        self.start()
        for width, language in ((1280, "de"), (720, "en"), (390, "en")):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.open("/sites")
            if language != "en":
                self.page.select_option("#ui-language", language)
            button = self.page.locator("#off-list .row-action")
            expect(button).to_be_visible()
            self.assert_apart(button, self.page.locator("#off-list .row"))
            offers = self.page.locator("#off-list .row .c-offers")
            if offers.is_visible():
                self.assert_apart(button, offers)
            self.assert_apart(button, self.page.locator("#off-list .row .c-addr"))
            # the action keeps the card's inner padding instead of touching its edge
            card = self.page.locator("#off-list").bounding_box()
            box = button.bounding_box()
            self.assertGreaterEqual(
                card["x"] + card["width"] - (box["x"] + box["width"]), 12, width
            )

    def test_a_long_custom_name_stays_off_the_address_in_the_table(self):
        name = "A" * 35
        custom_sources.save_definition({**new_definition(), "name": name})
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.start()
        self.open("/sites")
        key = self.page.locator("#working-list .row .key.custom")
        expect(key).to_have_attribute("title", name)
        self.assert_apart(key, self.page.locator("#working-list .row .c-addr"))
        cell = self.page.locator("#working-list .row .c-site")
        inside = key.evaluate(
            "(n, c) => n.getBoundingClientRect().right <= c.getBoundingClientRect().right + 0.5",
            cell.element_handle(),
        )
        self.assertTrue(inside)

    def test_a_saved_login_leaves_no_typed_text_in_the_form(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites/dl")
        form = self.page.locator("#login-form")
        form.locator("input[type=text]").fill("synthetic-user")
        form.locator("input[type=password]").fill("synthetic-password")
        form.locator("button[type=submit]").click()
        self.eventually(
            lambda: Config("DL").get("password") == "synthetic-password",
            "credentials saved",
        )
        self.page.wait_for_load_state("networkidle")
        self.page.locator(".row[data-row=login]").click()
        expect(self.page.locator("#login-form input[type=password]")).to_have_value("")

    def test_a_saved_address_leaves_no_typed_text_in_the_form(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.locator(".row[data-row=address]").click()
        self.page.locator("#address-form input").fill("atx.invalid")
        self.page.locator("#address-form button[type=submit]").click()
        self.eventually(lambda: hostname_of("at") == "atx.invalid", "address changed")
        expect(self.page.locator(".addr-title")).to_contain_text("atx.invalid")
        self.page.wait_for_load_state("networkidle")
        self.page.locator(".row[data-row=address]").click()
        expect(self.page.locator("#address-form input")).to_have_value("atx.invalid")

    def test_a_cleared_field_is_not_refilled_by_a_redraw(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.locator(".row[data-row=address]").click()
        field = self.page.locator("#address-form input")
        field.fill("")
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator(".result")).to_have_text("Found 4 releases")
        self.page.wait_for_load_state("networkidle")
        expect(field).to_have_value("")

    def test_a_redraw_keeps_the_caret_where_it_was(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        field = self.page.locator("#need-DL input[type=text]")
        field.fill("abcdef")
        field.evaluate("n => n.setSelectionRange(2, 2)")
        self.redraw()
        self.page.wait_for_timeout(200)
        expect(field).to_be_focused()
        self.assertEqual(
            [2, 2], field.evaluate("n => [n.selectionStart, n.selectionEnd]")
        )

    def test_a_saved_address_clears_the_old_test_result(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Test now").click()
        expect(self.page.locator(".result")).to_have_text("Found 4 releases")
        self.page.wait_for_load_state("networkidle")
        self.page.locator(".row[data-row=address]").click()
        self.page.locator("#address-form input").fill("atx.invalid")
        self.page.locator("#address-form button[type=submit]").click()
        self.eventually(lambda: hostname_of("at") == "atx.invalid", "address changed")
        expect(self.page.locator(".result")).to_have_text("")

    def test_the_help_page_uses_the_main_page_header_without_a_back_link(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")
        expect(self.page.locator("#site-AT")).to_be_visible()
        self.page.locator("#links-group a[href='/help#adding-sites']").click()
        expect(self.page).to_have_url(re.compile(r"/help#adding-sites$"))
        expect(self.page.locator(".help .dash-title")).to_have_text("Help")
        expect(self.page.locator(".crumb-up")).to_have_count(0)

    def test_the_back_link_keeps_the_board_filters(self):
        self.add_many(8)
        self.start()
        self.open("/sites")
        self.page.locator("#filter-button").click()
        self.page.locator('.facet-button[data-facet="lang"]').first.click()
        expect(self.page).to_have_url(re.compile("/sites#lang="))
        hash_part = self.page.url.split("#")[1]
        self.page.wait_for_load_state("networkidle")
        self.page.locator("#working-list a[data-key]").first.click()
        expect(self.page).to_have_url(re.compile("/sites/[a-z]+$"))
        self.page.wait_for_load_state("networkidle")
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(
            re.compile("/sites#" + re.escape(hash_part) + "$")
        )

    # --- 7.1: Add sheet, rows, one page per site -----------------------------------------
    def test_the_add_sheet_has_four_segments_with_one_field_each(self):
        self.add_site("dt", "dt.invalid")
        self.start()
        self.open("/sites")
        expect(self.page.locator("#add-sheet")).to_be_hidden()
        self.page.locator("#add-button").click()
        expect(self.page.locator("#add-sheet")).to_be_visible()
        tabs = self.page.locator("#segments [role=tab]")
        self.assertEqual(["Address", "List"], tabs.all_inner_texts())
        for segment in ("address", "list"):
            self.page.locator(f"#tab-{segment}").click()
            expect(self.page.locator(f"#tab-{segment}")).to_have_attribute(
                "aria-selected", "true"
            )
            panel = self.page.locator(f"#seg-{segment}")
            expect(panel).to_be_visible()
            expect(panel.locator(".add-field")).to_have_count(1)
            expect(panel.locator(".example")).to_be_visible()
            expect(self.page.locator(f"#add-{segment}-go")).to_be_disabled()
            self.page.locator(f"#add-{segment}").fill("x")
            expect(self.page.locator(f"#add-{segment}-go")).to_be_enabled()
            self.page.locator(f"#add-{segment}").fill("")
            self.assertEqual(
                1, self.page.locator("#add-sheet .segment:visible").count()
            )
        self.page.locator("#tab-address").focus()
        self.page.keyboard.press("ArrowRight")
        expect(self.page.locator("#tab-list")).to_be_focused()
        expect(self.page.locator("#seg-list")).to_be_visible()
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#add-sheet")).to_be_hidden()
        expect(self.page.locator("#add-button")).to_be_focused()

    def test_a_list_link_is_loaded_from_its_segment(self):
        self.add_site("dt", "dt.invalid")
        self.list_text = "AT = at.invalid\nBY = by.invalid"
        self.start()
        self.open("/sites")
        # the List takes a link to a list as well
        self.open_sheet("list").fill("https://lists.invalid/sites.txt")
        expect(self.page.locator("#add-list-go")).to_have_text("Load list")
        self.page.locator("#add-list-go").click()
        self.apply_plan({"new": 2})
        self.eventually(
            lambda: (
                (hostname_of("at"), hostname_of("by")) == ("at.invalid", "by.invalid")
            ),
            "listed sites added",
        )
        self.assertEqual(["https://lists.invalid/sites.txt"], self.fed)

    def test_search_and_filter_come_with_eight_sites_and_pills_are_gone(self):
        self.add_many(7)
        self.start()
        self.open("/sites")
        expect(self.page.locator("#working-list .row")).to_have_count(7)
        expect(self.page.locator("#searchbar")).to_be_hidden()
        expect(self.page.locator("#box")).to_have_count(0)
        expect(self.page.locator(".pill-button")).to_have_count(0)
        self.add_site("wd", "wd.invalid")
        self.open("/sites")
        expect(self.page.locator("#searchbar")).to_be_visible()
        expect(self.page.locator("#search")).to_have_attribute(
            "aria-label", "Search sites"
        )
        expect(self.page.locator("#filter-button")).to_be_visible()

    def test_a_row_says_one_status_sentence_and_the_offers(self):
        self.add_site("at", "at.invalid")
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        row = self.page.locator("#site-AT")
        expect(row.locator(".c-addr")).to_have_text("at.invalid")
        # a working row is quiet: the offers only, no status word
        expect(row.locator(".row-sub")).not_to_contain_text("Working")
        expect(row.locator(".row-sub")).to_contain_text("Movies")
        expect(row.locator(".row-go")).to_be_visible()
        expect(
            self.page.locator(".board-head, .c-login, .c-reader, .c-days")
        ).to_have_count(0)
        expect(self.page.locator("#need-DL strong").first).to_have_text("Login missing")

    def test_removing_a_site_acts_at_once_and_can_be_undone(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Remove AT").click()
        self.eventually(lambda: hostname_of("at") == "", "address cleared")
        expect(self.page.locator("#undo-toast")).to_be_visible()
        # no dead-end page: the overview shows the toast
        expect(self.page).to_have_url(f"{self.base}/sites")
        expect(self.page.locator("#undo-toast")).to_contain_text("Removed AT")
        self.page.wait_for_load_state("networkidle")
        self.page.locator("#undo-toast button").click()
        self.eventually(lambda: hostname_of("at") == "at.invalid", "address restored")
        expect(self.page).to_have_url(f"{self.base}/sites/at")
        expect(self.page.locator(".addr-title")).to_contain_text("at.invalid")
        expect(self.page.locator("#undo-toast")).to_be_hidden()

    def test_an_address_commits_with_enter_and_shows_the_new_value(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        row = self.page.locator(".row[data-row=address]")
        expect(row).to_have_attribute("aria-expanded", "false")
        row.click()
        expect(row).to_have_attribute("aria-expanded", "true")
        field = self.page.locator("#address-form input")
        expect(field).to_be_focused()
        field.fill("atx.invalid")
        self.page.keyboard.press("Enter")
        self.eventually(lambda: hostname_of("at") == "atx.invalid", "address saved")
        expect(self.page.locator(".addr-title")).to_contain_text("atx.invalid")
        expect(self.page.locator(".row[data-row=address] .row-value")).to_contain_text(
            "atx.invalid"
        )

    def test_the_site_page_has_setup_activity_and_about_and_equal_squares(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        expect(self.page.locator(".detail .group-title").first).to_be_visible()
        titles = self.page.locator(".detail .group-title").all_text_contents()
        self.assertEqual(
            ["Setup", "Activity \u00b7 last 7 days", "About"],
            [t.strip() for t in titles],
        )
        expect(self.page.locator(".hero")).to_have_count(1)
        expect(self.page.locator(".pill")).to_have_count(0)
        sizes = {
            (round(box["width"]), round(box["height"]))
            for box in (n.bounding_box() for n in self.page.locator(".day").all())
        }
        self.assertEqual(1, len(sizes), sizes)
        expect(self.page.locator(".day-col.today")).to_have_count(1)
        expect(self.page.locator(".remove-site")).to_have_text("Remove AT")
        # the only site has nothing to switch to
        expect(self.page.locator("#site-picker")).to_be_hidden()
        expect(self.page.locator(".picker-jump")).to_be_hidden()

    def test_a_custom_site_has_a_switch_off_row_with_undo(self):
        key = custom_sources.save_definition(new_definition())["key"]
        self.start()
        self.open(f"/sites/{key}")
        expect(self.page.locator(".row.switch-site")).to_have_text("Switch off")
        self.page.locator(".row.switch-site").click()
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"] is False,
            "switched off",
        )
        expect(self.page.locator("#undo-toast")).to_contain_text("Switched off")
        self.page.locator("#undo-toast button").click()
        self.eventually(
            lambda: custom_sources.load_definitions()[key]["enabled"], "switched on"
        )

    # --- UX 3: removal, inline edit, order, labels ------------------------------------------
    def test_a_removal_keeps_the_problem_and_its_undo_restores_the_exact_address(self):
        from quasarr.providers.hostname_issues import (
            get_hostname_issue,
            mark_hostname_issue,
        )

        Config("Hostnames").save("at", "www.At.invalid")
        mark_hostname_issue("at", "feed", "synthetic failure")
        self.start()
        self.open("/sites/at")
        self.remove_current_site()
        self.eventually(lambda: hostname_of("at") == "", "address cleared")
        self.assertIsNotNone(get_hostname_issue("at"))
        self.page.wait_for_load_state("networkidle")
        self.page.locator("#undo-toast button").click()
        self.eventually(lambda: hostname_of("at") == "www.At.invalid", "exact address")
        self.assertEqual("synthetic failure", get_hostname_issue("at")["error"])
        expect(self.page).to_have_url(f"{self.base}/sites/at")
        expect(self.page.locator(".hero-text strong")).to_have_text("Not working")

    def test_a_double_click_on_remove_removes_once(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.locator(".remove-site").dblclick()
        self.eventually(lambda: hostname_of("at") == "", "address cleared")
        expect(self.page.locator("#undo-toast")).to_be_visible()
        self.page.wait_for_load_state("networkidle")

    def test_an_address_is_saved_when_the_field_is_left_or_refused_in_place(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.open_part("address")
        field = self.page.locator("#address-form input")
        field.fill("att.invalid")
        self.page.locator("h1.addr-title").click()
        self.eventually(lambda: hostname_of("at") == "att.invalid", "saved on blur")
        # the page draws again after the save: its closed row shows the new address
        expect(self.page.locator(".row[data-row=address]")).to_contain_text(
            "att.invalid"
        )
        expect(self.page.locator("#panel-address")).to_be_hidden()
        self.open_part("address")
        field = self.page.locator("#address-form input")
        # an address that does not fit stays in the field with its error, the row stays open
        self.expected_statuses.add(400)
        field.fill("abc")
        self.page.locator("h1.addr-title").click()
        expect(self.page.locator("#address-form .form-note")).not_to_be_empty()
        expect(self.page.locator("#panel-address")).to_be_visible()
        self.assertEqual("att.invalid", hostname_of("at"))
        self.problems = [p for p in self.problems if "Failed to load resource" not in p]

    def test_escape_closes_an_open_row_without_saving(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.open_part("address")
        self.page.locator("#address-form input").fill("att.invalid")
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#panel-address")).to_be_hidden()
        expect(self.page.locator(".row[data-row=address]")).to_be_focused()
        self.page.wait_for_timeout(300)
        self.assertEqual("at.invalid", hostname_of("at"))

    def test_the_site_list_follows_the_board_order_and_names_custom_sites(self):
        self.add_site("at", "at.invalid")
        self.add_site("by", "by.invalid")
        self.add_site("dl", "dl.invalid")
        saved = custom_sources.save_definition(new_definition())
        self.assertEqual("", sites_setup.set_site_enabled(saved["key"], False))
        self.start()
        self.open("/sites/at")
        # DL needs its login, AT and BY work, the custom site is last
        expect(self.page.locator("#site-picker .addr")).to_have_text(
            ["dl.invalid", "at.invalid", "by.invalid", "Synthetic"]
        )
        expect(self.page.locator("#site-picker small")).to_have_text(
            ["Needs you", "Switched off"]
        )

    def test_a_site_without_activity_has_no_legend_and_custom_rows_have_a_short_badge(
        self,
    ):
        self.add_site("at", "at.invalid")
        custom_sources.save_definition(new_definition())
        self.start()

        def quiet(route):
            data = route.fetch().json()
            data["days"] = [{"day": day["day"], "state": None} for day in data["days"]]
            route.fulfill(json=data)

        self.page.route("**/api/sites/at/detail", quiet)
        self.open("/sites/at")
        expect(self.page.locator(".group.activity")).to_be_visible()
        expect(self.page.locator(".group.activity .group-foot")).to_have_count(0)
        self.page.unroute("**/api/sites/at/detail")
        self.open("/sites")
        badge = self.page.locator("#working-list .site-row .key.custom")
        expect(badge).to_have_text("SY")
        expect(badge).to_have_attribute("title", "Synthetic")
        expect(self.page.locator("#working-list .site-row .site-name")).to_have_text(
            "Synthetic"
        )

    # --- UX 6: Sites ---------------------------------------------------------------------
    def test_sites_missing_the_same_service_share_one_need_card(self):
        self.add_site("at", "at.invalid")
        self.add_site("by", "by.invalid")
        self.add_site("dl", "dl.invalid")
        self.start()

        def lacking(route):
            data = route.fetch().json()
            for site in data["sites"]:
                if site["key"] in ("AT", "BY"):
                    site["missing"] = ["Radarr or Sonarr"]
            route.fulfill(json=data)

        self.page.route("**/api/sites", lacking)
        self.open("/sites")
        merged = self.page.locator(".need-card:has(.need-keys)")
        expect(merged).to_have_count(1)
        expect(merged.locator(".need-head strong")).to_contain_text("needed")
        expect(merged.locator(".need-keys a")).to_have_text(["AT", "BY"])
        expect(merged.locator(".need-fixes .btn-primary")).to_have_count(1)
        # a missing login stays its own card
        expect(self.page.locator("#need-DL")).to_have_count(1)
        expect(self.page.locator("#need-AT")).to_have_count(1)

    def test_a_single_known_address_is_a_sentence_with_one_button(self):
        self.detected = [("at.invalid", {"key": "AT", "rows": 5})]
        self.start()
        self.open("/sites")
        self.paste("at.invalid")
        expect(self.page.locator("#plan-bar")).to_be_hidden()
        expect(self.page.locator("#plan-counts")).to_be_hidden()
        expect(self.page.locator("#plan-rows")).to_contain_text("at.invalid is AT")
        expect(self.page.locator("#apply")).to_have_text("Add AT")
        self.page.locator("#apply").click()
        self.eventually(lambda: hostname_of("at") == "at.invalid", "address added")

    def test_a_single_unknown_address_is_not_recognised_without_the_word_reader(self):
        self.start()
        self.open("/sites")
        self.paste("zz.invalid")
        rows = self.page.locator("#plan-rows")
        expect(rows).to_contain_text("Quasarr doesn’t recognise zz.invalid")
        expect(rows).to_contain_text("Teach Quasarr to read it")
        self.assertNotIn("reader", rows.inner_text().lower())

    def test_picking_a_candidate_for_an_unknown_address_says_what_it_changes(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        self.paste("dlx.invalid")
        rows = self.page.locator("#plan-rows")
        expect(rows).to_contain_text("Quasarr doesn’t recognise dlx.invalid")
        expect(self.page.locator("#apply")).to_be_hidden()
        # a site already added says on its button that it would be replaced
        pick = rows.get_by_role("button", name="DL · replaces dl.invalid")
        expect(pick).to_be_visible()
        pick.click()
        expect(rows).to_contain_text("Change DL from dl.invalid to dlx.invalid")
        expect(self.page.locator("#apply")).to_have_text("Update DL")

    def test_closing_one_unknown_address_leaves_no_leftover(self):
        self.start()
        self.open("/sites")
        self.paste("zz.invalid")
        expect(self.page.locator("#plan-rows")).to_contain_text("zz.invalid")
        self.page.locator("#plan-close").click()
        expect(self.page.locator("#plan")).to_be_hidden()
        expect(self.page.locator("#plan-strip")).to_be_hidden()

    def test_a_site_missing_a_service_says_so_in_board_words_on_its_page(self):
        self.add_site("at", "at.invalid")
        self.start()

        def lacking(route):
            data = route.fetch().json()
            for site in data.get("sites", [data] if "key" in data else []):
                if str(site.get("key", "")).upper() == "AT":
                    site["missing"] = ["Radarr or Sonarr"]
            route.fulfill(json=data)

        self.page.route("**/api/sites**", lacking)
        self.open("/sites")
        expect(
            self.page.locator(".need-card:has(.need-keys) .need-head strong")
        ).to_have_text("Radarr or Sonarr needed")
        self.page.evaluate(
            """() => { const p = document.getElementById('ui-language'); p.value = 'de';
            p.dispatchEvent(new Event('change', {bubbles: true})); }"""
        )
        expect(
            self.page.locator(".need-card:has(.need-keys) .need-head strong")
        ).to_have_text("Radarr oder Sonarr nötig")
        # the site's own page says the same, in amber, not "Not working"
        self.open("/sites/at")
        expect(self.page.locator(".site-status.hero")).to_contain_text(
            "Radarr oder Sonarr nötig · Suchen überspringen AT"
        )
        expect(self.page.locator(".site-status.hero .status-light")).to_have_class(
            re.compile(r"\bwarn\b")
        )

    def test_the_add_sheet_labels_are_the_same_at_every_width(self):
        self.start()
        self.add_site("dt", "dt.invalid")
        texts = []
        for width in (360, 1280):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.open("/sites")
            self.page.locator("#add-button").click()
            texts.append(self.page.locator("#segments [role=tab]").all_inner_texts())
        self.assertEqual(texts[0], texts[1])
        self.assertEqual(["Address", "List"], texts[0])

    def test_the_list_counts_lines_not_words(self):
        self.start()
        self.open("/sites")
        field = self.open_sheet("list")
        field.fill("AT = at.invalid\n\nDT = dt.invalid\n")
        expect(self.page.locator("#add-list-go")).to_be_enabled()
        self.page.locator("#add-list-go").click()
        # the blank line is not a line
        expect(self.page.locator("#plan-counts .legend-button b").first).to_have_text(
            "2"
        )

    def test_a_working_row_has_no_status_word_and_expanders_use_a_chevron(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")
        expect(self.page.locator("#site-AT")).not_to_contain_text("Working")
        # a row that opens a page keeps the arrow; one that expands in place points down
        expect(self.page.locator("#site-AT .row-go")).to_have_text("›")
        self.assertEqual(
            "none",
            self.page.locator("#site-AT .row-go").evaluate(
                "e => getComputedStyle(e).transform"
            ),
        )
        self.open("/sites/at")
        expander = self.page.locator(".row[aria-expanded] .row-go").first
        expect(expander).to_be_visible()
        self.assertNotEqual(
            "none", expander.evaluate("e => getComputedStyle(e).transform")
        )

    def test_a_site_without_data_is_not_tested_yet_not_working(self):
        self.add_site("at", "at.invalid")
        self.start()

        def quiet(route):
            data = route.fetch().json()
            data["days"] = [{"day": day["day"], "state": None} for day in data["days"]]
            route.fulfill(json=data)

        self.page.route("**/api/sites/at/detail", quiet)
        self.open("/sites/at")
        expect(self.page.locator(".hero strong")).to_have_text("Not tested yet")
        expect(self.page.locator(".group.activity .days")).to_have_count(0)

    def test_leftovers_of_an_import_survive_a_reload(self):
        self.detected = []
        self.start()
        self.open("/sites")
        self.paste("DT = dt.invalid\nzz.invalid", "Check 2 lines")
        self.page.locator("#apply").click()
        strip = self.page.locator("#plan-strip")
        expect(strip).to_contain_text("zz.invalid isn’t recognised yet")
        self.page.wait_for_load_state("networkidle")
        self.page.reload()
        expect(self.page.locator("#plan-strip")).to_contain_text(
            "zz.invalid isn’t recognised yet"
        )
        # Review opens the plan with the leftover row
        self.page.locator("#plan-strip").click()
        expect(self.page.locator("#plan")).to_be_visible()
        expect(self.page.locator("#plan-rows")).to_contain_text("zz.invalid")

    def test_the_add_sheet_tabs_never_wrap_in_any_language_at_360(self):
        self.page.set_viewport_size({"width": 360, "height": 780})
        # with no site yet the sheet is already open in the page: add one so the button opens it
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")
        self.page.locator("#add-button").click()
        for language in (*LANGUAGES, "en"):
            # at 360 the picker sits behind the menu button: change it as the page does
            self.page.evaluate(
                """language => {
                    const picker = document.getElementById('ui-language');
                    picker.value = language;
                    picker.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                language,
            )
            # the catalog loads on its own time: wait for the page to speak it
            self.page.wait_for_function(
                "language => document.documentElement.lang === language", arg=language
            )
            self.page.wait_for_function(
                """() => [...document.querySelectorAll('#segments button')].every(button =>
                    button.scrollWidth <= button.clientWidth && button.clientHeight < 60)"""
            )

    def test_the_language_names_follow_the_page_language(self):
        de = self.german()
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites/at")
        self.page.select_option("#ui-language", "de")
        expect(
            self.page.locator(".detail .group-list .row", has_text=de["Language"])
        ).to_contain_text(de["English"])

    def test_resetting_a_reader_asks_in_an_app_dialog(self):
        self.add_site("at", "at.invalid")
        urls = dict(shipped_definition("at")["urls"])
        urls["search"] = "https://{host}/find?q={query}"
        save_override("at", {"urls": urls})
        self.start()
        self.open("/sites/at")
        self.page.get_by_role("button", name="Use the built-in reader…").click()
        dialog = self.page.locator("dialog.status-modal")
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="Cancel").click()
        self.assertIn("at", load_overrides())

    # --- UX 4: Safari, keyboard focus, badges, sheet --------------------------------------
    def cancel_change_address(self, page):
        """Press Cancel on a board card's open address form with a real pointer."""
        page.goto(self.base + "/sites")
        card = page.locator("#need-BY")
        card.get_by_text("Change address").click()
        field = card.locator("input[type=text]")
        field.fill("by2.invalid")
        box = card.get_by_role("button", name="Cancel").bounding_box()
        page.mouse.move(box["x"] + 5, box["y"] + 5)
        page.mouse.down()
        page.wait_for_timeout(150)
        page.mouse.up()
        page.wait_for_timeout(700)
        self.assertEqual("by.invalid", hostname_of("by"))
        expect(card.get_by_text("Change address")).to_be_visible()

    def test_cancel_does_not_save_the_typed_address_in_chromium_and_webkit(self):
        from quasarr.providers.hostname_issues import mark_hostname_issue

        self.add_site("by", "by.invalid")
        mark_hostname_issue("by", "feed", "synthetic failure")
        self.start()
        self.cancel_change_address(self.page)
        try:
            browser = self.playwright.webkit.launch()
        except Exception as error:  # the engine is not installed on this machine
            self.skipTest(f"WebKit is not available: {error}")
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 1000, "height": 900})
        self.cancel_change_address(page)

    def test_a_keyboard_remove_focuses_undo_and_undo_returns_to_the_remove_row(self):
        self.add_site("at", "at.invalid")
        self.add_site("by", "by.invalid")
        self.start()
        self.open("/sites/at")
        self.page.locator(".remove-site").focus()
        self.page.keyboard.press("Enter")
        expect(self.page).to_have_url(f"{self.base}/sites")
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.wait_for_load_state("networkidle")
        self.page.keyboard.press("Enter")
        expect(self.page).to_have_url(f"{self.base}/sites/at")
        expect(self.page.locator(".remove-site")).to_be_focused()

    def test_a_custom_site_can_be_tested_from_its_header(self):
        key = custom_sources.save_definition(new_definition())["key"]
        self.start()
        with patch.object(custom_suggest, "trial_custom_rows", return_value=4):
            self.open(f"/sites/{key}")
            self.page.get_by_role("button", name="Test now").click()
            expect(self.page.locator(".result")).to_have_text("Found 4 releases")

    def test_custom_badges_are_initials_and_never_a_built_in_key(self):
        for name in ("Source Two", "Mine", "Dl Extra", "Solo"):
            custom_sources.save_definition({**new_definition(), "name": name})
        self.start()
        self.open("/sites")
        badges = self.page.locator("#working-list .site-row .key.custom")
        expect(badges).to_have_count(4)
        shown = sorted(badges.all_text_contents())
        # "Dl Extra" would read DE, a built-in key: it gets a dot instead
        keys = {key.upper() for key in get_template_keys()}
        for text in shown:
            self.assertNotIn(" ", text)
            self.assertNotIn(text, keys)
        self.assertIn("ST", shown)
        self.assertIn("MI", shown)

    def test_the_phone_add_sheet_has_a_backdrop_and_a_grabber(self):
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")
        self.open_sheet("address")
        backdrop = self.page.locator("#sheet-backdrop")
        expect(backdrop).to_be_visible()
        expect(self.page.locator(".sheet-handle")).to_be_visible()
        expect(self.page.locator("#add-sheet")).to_have_attribute("aria-modal", "true")
        # a tap on the dimmed page closes it; so does Escape
        self.page.mouse.click(195, 40)
        expect(self.page.locator("#add-sheet")).to_be_hidden()
        expect(backdrop).to_be_hidden()
        self.open_sheet("address")
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#add-sheet")).to_be_hidden()
        expect(backdrop).to_be_hidden()

    def test_the_phone_tabs_are_two_tabs_are_one_row_in_every_language(self):
        self.page.set_viewport_size({"width": 360, "height": 780})
        self.start()
        self.open("/sites")
        self.open_sheet("address")
        for language in (*LANGUAGES, "en"):
            self.page.evaluate(
                """language => {
                    const picker = document.getElementById('ui-language');
                    picker.value = language;
                    picker.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                language,
            )
            self.page.wait_for_timeout(150)
            rows = self.page.evaluate(
                """() => [...document.querySelectorAll('#segments button')].map(button => [
                    Math.round(button.getBoundingClientRect().top),
                    button.scrollWidth <= button.clientWidth,
                    button.innerText.trim().length])"""
            )
            self.assertEqual(1, len({top for top, _, _ in rows}), language)
            self.assertTrue(all(fits and length for _, fits, length in rows), language)

    # --- UX 5: sheets, labels, undo failures ------------------------------------------------
    def webkit_page(self, width=390, height=820):
        try:
            browser = self.playwright.webkit.launch()
        except Exception as error:  # the engine is not installed on this machine
            self.skipTest(f"WebKit is not available: {error}")
        self.addCleanup(browser.close)
        return browser.new_page(viewport={"width": width, "height": height})

    def test_a_custom_badge_that_reads_as_a_built_in_key_gets_a_dot_everywhere(self):
        key = custom_sources.save_definition(
            {**new_definition(), "name": "At Tracker"}
        )["key"]
        self.start()
        self.open("/sites")
        expect(self.page.locator("#working-list .site-row .key.custom")).to_have_text(
            "A•"
        )
        self.open(f"/sites/{key}")
        expect(self.page.locator(".detail-top .key")).to_have_text("A•")

    def test_tab_and_shift_tab_stay_inside_the_phone_sheet_in_chromium_and_webkit(self):
        self.add_site("at", "at.invalid")
        self.start()
        self.page.set_viewport_size({"width": 390, "height": 820})
        for page in (self.page, self.webkit_page()):
            page.goto(self.base + "/sites")
            expect(page.locator("#skeleton")).to_be_hidden()
            page.locator("#add-button").focus()
            page.keyboard.press("Enter")
            expect(page.locator("#add-sheet")).to_be_visible()
            for key in ["Tab"] * 6 + ["Shift+Tab"] * 6:
                page.keyboard.press(key)
                self.assertTrue(
                    page.evaluate(
                        "document.getElementById('add-sheet').contains(document.activeElement)"
                    ),
                    key,
                )

    def test_the_grabber_belongs_to_the_open_phone_sheet_only(self):
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.start(setup=True)
        self.open("/")
        # the first-run sheet is part of the page: no grabber
        expect(self.page.locator("#add-sheet")).to_be_visible()
        expect(self.page.locator(".sheet-handle")).to_be_hidden()

    def test_sign_in_fields_have_visible_labels(self):
        self.add_site("dl", "dl.invalid")
        self.start()
        self.open("/sites")
        card = self.page.locator("#need-DL")
        expect(card.locator(".field-label")).to_have_text(["Username", "Password"])
        self.open("/sites/dl")
        expect(self.page.locator("#login-form .field-label")).to_have_text(
            ["Username", "Password"]
        )

    def swipe(self, start_y, distance, steps, pause=0):
        box = self.page.locator(".sheet-handle").bounding_box()
        x = box["x"] + box["width"] / 2
        self.page.mouse.move(x, start_y)
        self.page.mouse.down()
        for step in range(1, steps + 1):
            self.page.mouse.move(x, start_y + distance * step / steps)
            if pause:
                self.page.wait_for_timeout(pause)
        return self.page.mouse

    def test_a_swipe_down_dismisses_the_phone_sheet_and_a_short_drag_springs_back(self):
        self.page.set_viewport_size({"width": 390, "height": 820})
        self.add_site("at", "at.invalid")
        self.start()
        self.open("/sites")
        self.open_sheet("address")
        handle = self.page.locator(".sheet-handle").bounding_box()
        # a short, slow drag moves the sheet and lets it go back
        mouse = self.swipe(handle["y"] + 14, 40, 4, pause=120)
        moved = self.page.evaluate(
            "getComputedStyle(document.getElementById('add-sheet')).transform"
        )
        self.assertNotIn(moved, ("none", "matrix(1, 0, 0, 1, 0, 0)"))
        mouse.up()
        expect(self.page.locator("#add-sheet")).to_be_visible()
        self.page.wait_for_timeout(400)
        self.assertEqual(
            "",
            self.page.evaluate("document.getElementById('add-sheet').style.transform"),
        )
        # a quick flick down closes it, and the page is usable again
        handle = self.page.locator(".sheet-handle").bounding_box()
        self.swipe(handle["y"] + 14, 120, 4).up()
        expect(self.page.locator("#add-sheet")).to_be_hidden()
        expect(self.page.locator("#sheet-backdrop")).to_be_hidden()
        expect(self.page.locator("#add-button")).to_be_focused()

    def test_a_failed_undo_of_switch_off_says_so_and_keyboard_focus_follows(self):
        key = custom_sources.save_definition(new_definition())["key"]
        self.start()
        calls = []

        def enabled(route):
            calls.append(route.request.post_data_json)
            if len(calls) == 1:
                route.continue_()
            else:
                route.fulfill(
                    status=400, json={"success": False, "error": "synthetic refusal"}
                )

        self.page.route("**/api/sites/*/enabled", enabled)
        self.expected_statuses.add(400)
        self.open(f"/sites/{key}")
        row = self.page.locator(".switch-site")
        row.focus()
        self.page.keyboard.press("Enter")
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        self.page.keyboard.press("Enter")
        expect(self.page.locator("#undo-toast")).to_contain_text("Undo failed")
        expect(self.page.locator("#undo-toast")).to_contain_text("synthetic refusal")
        self.assertEqual([{"enabled": False}, {"enabled": True}], calls)
        self.problems = [p for p in self.problems if "Failed to load resource" not in p]


if __name__ == "__main__":
    unittest.main()
