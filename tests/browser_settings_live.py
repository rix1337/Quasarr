"""Settings pages against the real Bottle backend with temporary storage and no network.

Run with uv run --with playwright python -X utf8 tests/browser_settings_live.py.
Set SETTINGS_SHOTS to a directory to keep a screenshot of every page at 390 and 1280.
Only the outside world is replaced: the JDownloader login, the browser solver and
*arr connection checks. Every save is then read back from the stored state.
"""

import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from socketserver import ThreadingMixIn
from unittest.mock import patch
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from playwright.sync_api import expect, sync_playwright

from quasarr.api import create_app
from quasarr.constants import LINK_PROTECTION_NAMES
from quasarr.i18n import LANGUAGES
from quasarr.providers import auth, shared_state, web_server
from quasarr.search.sources.templates import get_template_keys
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.settings import SLUGS

WIDTHS = (390, 720, 1280)
# the background requests a page makes on its own; WebKit reports one cut off by a click as "cancelled"
POLLERS = (
    "/api/captcha/pending",
    "/api/packages/status",
    "/api/settings/status",
    "/api/sites?view=",
    "/api/jdownloader/verify",
)
DISCORD = "https://discord.com/api/webhooks/123456/synthetic-token"
TELEGRAM = "123456789:" + "A" * 35


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class _Threaded(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    request_queue_size = 128


def serve(app):
    server = web_server.Server()
    server.routes = (app, threading.Event(), False)
    httpd = make_server(
        "127.0.0.1", 0, server, server_class=_Threaded, handler_class=_Quiet
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


class SettingsLiveTests(unittest.TestCase):
    browser_name = "chromium"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.values = {
            "dbfile": str(Path(tmp) / "Quasarr.db"),
            "configfile": str(Path(tmp) / "Quasarr.ini"),
            "internal_address": "http://127.0.0.1:1",
            "external_address": "http://127.0.0.1:1",
            "user_agent": "UA/1.0",
            "sites": [key.upper() for key in get_template_keys()],
            "config": Config,
            "database": DataBase,
        }
        self.enterContext(patch.object(shared_state, "values", self.values))
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        self.enterContext(patch.object(auth, "_AUTH_USER", ""))
        self.enterContext(patch.object(auth, "_AUTH_PASS", ""))
        Config("API").save("key", "synthetic-api-key")
        Config("Downloader").save("backend", "jdownloader")
        self.verified = []
        for target, replacement in (
            ("quasarr.providers.utils.is_browser_solver_available", lambda *_: True),
            ("quasarr.storage.setup.radarr._verify_credentials", self.verify("Radarr")),
            ("quasarr.storage.setup.sonarr._verify_credentials", self.verify("Sonarr")),
        ):
            self.enterContext(patch(target, replacement))
        self.enterContext(
            patch.object(
                shared_state,
                "get_devices",
                lambda *_: [{"name": "box"}, {"name": "pc"}],
            )
        )
        self.enterContext(patch.object(shared_state, "set_device", self.set_device))
        self.delivered = True
        self.delay = 0
        self.enterContext(
            patch(
                "quasarr.providers.notifications.discord.send",
                self.deliver,
            )
        )
        for provider in ("telegram", "pushover"):
            self.enterContext(
                patch(f"quasarr.providers.notifications.{provider}.send", self.deliver)
            )

        app = create_app()
        httpd, self.base = serve(app)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)

        self.problems = []
        playwright = self.enterContext(sync_playwright())
        try:
            browser = getattr(playwright, self.browser_name).launch()
        except Exception as error:
            self.skipTest(f"{self.browser_name} is not installed: {error}")
        self.addCleanup(browser.close)
        self.page = browser.new_page(
            locale="en", viewport={"width": 1280, "height": 900}
        )
        self.page.set_default_timeout(8000)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.on(
            "console",
            lambda m: m.type == "error" and self.problems.append(f"console: {m.text}"),
        )
        self.page.on("pageerror", lambda e: self.problems.append(f"pageerror: {e}"))
        self.page.on("requestfailed", self.failed)
        self.page.on(
            "response",
            lambda r: (
                r.status >= 400 and self.problems.append(f"HTTP {r.status}: {r.url}")
            ),
        )
        self.addCleanup(lambda: self.assertEqual([], self.problems))

    # --- the outside world, replaced ----------------------------------------------
    def verify(self, name):
        def check(_state, url, api_key):
            self.verified.append((name, url, api_key))
            return True, None

        return check

    def deliver(self, *_, **__):
        time.sleep(self.delay)
        return self.delivered

    def set_device(self, user, password, device):
        self.values["device"] = object()
        return True

    def failed(self, request):
        # a poller is cut off when a click leaves the page; WebKit calls that "cancelled"
        if request.failure == "net::ERR_ABORTED":
            return
        if request.failure == "cancelled" and any(
            poller in request.url for poller in POLLERS
        ):
            return
        self.problems.append(f"request failed: {request.url} {request.failure}")

    # --- helpers ---------------------------------------------------------------------
    def open(self, path):
        if self.page.url != "about:blank":
            self.page.wait_for_load_state("networkidle")
        self.page.goto(self.base + path)
        self.page.wait_for_load_state("networkidle")

    def status_line(self):
        return self.page.locator("#page-status").inner_text().strip()

    def no_sideways_scroll(self, what):
        overflow = self.page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        self.assertLessEqual(overflow, 0, f"{what} scrolls sideways by {overflow}px")

    def shot(self, name, width):
        folder = os.environ.get("SETTINGS_SHOTS")
        if folder:
            Path(folder).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(
                path=str(Path(folder) / f"{name}-{width}.png"), full_page=True
            )

    # --- the board and every page at three widths ------------------------------------
    def test_board_overview_and_every_page_fit_three_widths(self):
        pages = [("overview", "/"), ("settings", "/settings")] + [
            (slug, f"/settings/{slug}") for slug in SLUGS
        ]
        for width in WIDTHS:
            self.page.set_viewport_size({"width": width, "height": 900})
            for name, path in pages:
                self.open(path)
                expect(self.page.locator(".inner")).to_be_visible()
                if path.startswith("/settings/"):
                    expect(self.page.locator(".crumb-up")).to_be_visible()
                    expect(self.page.locator(".page-title")).to_be_visible()
                self.no_sideways_scroll(f"{path} at {width}")
                if width in (390, 1280):
                    self.shot(name, width)

    def test_cards_lead_to_pages_and_pages_lead_back(self):
        self.open("/settings")
        for slug in SLUGS:
            expect(self.page.locator(f"#card-{slug}")).to_be_visible()
        self.page.locator("#card-timeouts").click()
        expect(self.page).to_have_url(f"{self.base}/settings/timeouts")
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(f"{self.base}/settings")
        # the navigation shows where the user is
        expect(
            self.page.locator('.primary-nav a[aria-current="page"]')
        ).to_have_attribute("href", "/settings")

    def test_overview_tiles_link_to_their_pages(self):
        self.open("/")
        expect(self.page.locator("#settings-menu")).to_have_count(0)
        expect(self.page.locator("main input, main details")).to_have_count(0)
        expect(self.page.locator("#tile-downloader .tile-title")).to_have_text(
            "JDownloader"
        )
        # Packages says what JDownloader is doing, not just where to look
        expect(self.page.locator("#tile-packages .tile-status")).to_have_text(
            "Downloader disconnected"
        )
        # the red light belongs to the JDownloader tile alone
        expect(self.page.locator("#tile-packages .status-light.error")).to_have_count(0)
        # never set up: amber, and still the only tile that says so
        expect(self.page.locator("#tile-downloader .status-light.warn")).to_have_count(
            1
        )
        expect(self.page.locator(".tile .status-light.error")).to_have_count(0)
        # no sites added is amber, not red: nothing is broken
        expect(self.page.locator("#tile-sites .status-light")).to_have_class(
            "status-light warn"
        )
        # CAPTCHAs: a tile, no banner on top of it
        expect(self.page.locator("#captcha-action")).to_have_count(0)
        expect(self.page.locator("#tile-flaresolverr")).to_have_count(0)
        self.page.locator("#tile-downloader").click()
        expect(self.page).to_have_url(f"{self.base}/settings/downloader")
        self.open("/")
        self.page.locator("#tile-sites").click()
        expect(self.page).to_have_url(f"{self.base}/sites")

    def test_browser_locales_choose_the_right_catalog_until_the_user_overrides_it(self):
        for locale, language, title in (
            ("zh-CN", "zh", "设置"),
            ("ru-RU", "ru", "Настройки"),
            ("pt-BR", "pt", "Configurações"),
            ("it-IT", "it", "Impostazioni"),
            ("uk-UA", "uk", "Налаштування"),
        ):
            with self.subTest(locale=locale):
                page = self.page.context.browser.new_page(locale=locale)
                try:
                    page.goto(self.base + "/settings")
                    expect(page.locator("html")).to_have_attribute("lang", language)
                    expect(page.locator(".dash-title")).to_have_text(title)
                    page.select_option("#ui-language", "en")
                    page.reload()
                    expect(page.locator(".dash-title")).to_have_text("Settings")
                finally:
                    page.close()

    def test_help_diagram_fits_phones_in_every_language(self):
        self.open("/help")
        diagram = self.page.locator(".help-diagram")
        expect(diagram.locator("img")).to_be_visible()
        expect(diagram.locator(".help-flow")).to_be_hidden()
        self.page.set_viewport_size({"width": 320, "height": 740})
        self.page.locator(".menu-toggle").click()
        for language in ("en", *LANGUAGES):
            self.page.select_option("#ui-language", language)
            expect(self.page.locator("html")).to_have_attribute("lang", language)
            expect(diagram.locator("img")).to_be_hidden()
            expect(diagram.locator(".help-flow")).to_be_visible()
            self.no_sideways_scroll(language)
        expect(diagram).to_have_attribute("href", re.compile(r"/architecture\.svg"))

    def test_the_back_link_names_the_page_it_leads_to_in_every_language(self):
        # a page of the same section leads up, any other page leads back
        for start, tile, page, target in (
            ("/", "#tile-downloader", "Overview", "/"),
            ("/settings/radarr", ".pager-next", "Settings", "/settings"),
        ):
            for language in ("en", *LANGUAGES):
                self.open(start)
                self.page.select_option("#ui-language", language)
                self.page.locator(tile).click()
                crumb = self.page.locator(".crumb-up")
                expect(crumb).to_have_attribute("href", target)
                name = page
                if language != "en":
                    catalog = Path(web_server.__file__).parents[1] / "web/static/i18n"
                    text = (catalog / f"{language}.json").read_text(encoding="utf-8")
                    name = json.loads(text)[page]
                expect(crumb.locator("[data-ui]")).to_have_text(name)
                crumb.click()
                expect(self.page).to_have_url(self.base + target)

    def test_a_jump_to_the_downloader_list_does_not_use_up_the_way_back(self):
        self.page.set_viewport_size({"width": 390, "height": 800})
        self.open("/")
        self.page.locator("#tile-downloader").click()
        self.page.locator(".picker-jump").click()
        expect(self.page.locator("#downloaders")).to_be_in_viewport()
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(f"{self.base}/")

    def test_desktop_language_picker_keeps_space_for_the_globe(self):
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.open("/")
        picker = self.page.locator("#ui-language")
        expect(picker).to_be_visible()
        metrics = picker.evaluate(
            """select => {
                const style = getComputedStyle(select);
                const globe = select.parentElement.querySelector('svg').getBoundingClientRect();
                const box = select.getBoundingClientRect();
                return {paddingLeft: parseFloat(style.paddingLeft), height: box.height,
                        globeRight: globe.right - box.left};
            }"""
        )
        self.assertGreaterEqual(metrics["paddingLeft"], metrics["globeRight"] + 4)
        self.assertGreaterEqual(metrics["height"], 39)

    def test_github_account_is_a_connection_at_mobile_width(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.enterContext(
            patch("quasarr.api.config.sponsors.settings_available", return_value=True)
        )
        Config("SponsorsHelper").save("github_token", "synthetic-github-token")
        Config("SponsorsHelper").save("twocaptcha", "synthetic-key")
        self.enterContext(
            patch(
                "quasarr.providers.twocaptcha.request_account",
                return_value=("ok", "$5.00"),
            )
        )
        self.values.update(helper_active=True, helper_last_seen=time.time())
        self.open("/")
        tile = self.page.locator("#tile-downloader + #tile-github")
        expect(tile).to_be_visible()
        expect(tile).to_have_attribute("href", "/settings/github")
        expect(tile.locator(".status-light")).to_have_class("status-light ok")
        self.open("/settings")
        link = self.page.locator("#card-downloader + #card-github")
        expect(link.locator(".status-light")).to_have_class("status-light ok")
        link.click()
        expect(self.page.locator(".settings-page .page-title")).to_have_text(
            "CAPTCHA solving"
        )
        expect(self.page.locator(".page-status")).to_contain_text("Active")
        expect(self.page.get_by_role("button", name="Sign in to GitHub")).to_have_count(
            0
        )
        key_link = self.page.get_by_role("link", name="Get a 2Captcha key")
        expect(key_link).to_be_visible()
        expect(key_link).to_have_attribute("href", "/go/2c")
        expect(self.page.get_by_text("DeathByCaptcha")).to_have_count(0)
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(f"{self.base}/settings")

    def test_an_empty_balance_blocks_solving_after_the_page_is_shown(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.enterContext(
            patch("quasarr.api.config.sponsors.settings_available", return_value=True)
        )
        self.page.context.route(
            "https://2captcha.com/**", lambda route: route.fulfill(body="Test 2Captcha")
        )
        Config("SponsorsHelper").save("github_token", "synthetic-github-token")
        Config("SponsorsHelper").save("twocaptcha", "synthetic-key")
        self.values.update(helper_active=True, helper_last_seen=time.time())
        account = self.enterContext(
            patch("quasarr.providers.twocaptcha.request_account")
        )
        places = (
            ("/", "#tile-github"),
            ("/settings", "#card-github"),
            ("/settings/github", "#solving-status"),
        )
        for state, balance in (("empty", "$0.00"), ("low", "$0.40"), ("ok", "$5.00")):
            account.return_value = (state, balance)
            for path, place in places:
                with self.subTest(state=state, path=path):
                    # nothing is known yet: the page itself brings the balance
                    self.values.pop("twocaptcha_account", None)
                    self.open(path)
                    alert = self.page.locator("#solving-alert")
                    light = {"empty": "error", "low": "warn", "ok": "ok"}[state]
                    expect(self.page.locator(f"{place} .status-light")).to_have_class(
                        f"status-light {light}"
                    )
                    if state == "ok":
                        expect(alert).to_be_hidden()
                        continue
                    expect(alert).to_have_class(f"solving-alert {light}")
                    expect(alert).to_contain_text(balance)
                    expect(self.page.locator(place)).to_contain_text(balance)
                    link = alert.get_by_role("link", name="Top up 2Captcha")
                    expect(link).to_have_attribute("href", "/go/2c")
                    if shots := os.environ.get("SETTINGS_SHOTS"):
                        name = f"solving-{state}-{place[1:]}.png"
                        self.page.screenshot(path=f"{shots}/{name}")
                    with self.page.expect_popup() as popup:
                        link.click()
                    expect(popup.value).to_have_url(
                        "https://2captcha.com/?from=27506687"
                    )
                    popup.value.close()

        account.return_value = ("empty", "$0.00")
        self.values.pop("twocaptcha_account", None)
        self.open("/")
        self.page.locator("#ui-language").select_option("de")
        alert = self.page.locator("#solving-alert")
        expect(alert).to_contain_text("Die automatische CAPTCHA-Lösung ist blockiert.")
        expect(alert.get_by_role("link")).to_have_text("2Captcha aufladen")
        expect(self.page.locator("#tile-github")).to_contain_text("Blockiert")

    def test_twocaptcha_link_opens_even_with_popups_blocked(self):
        self.enterContext(
            patch("quasarr.api.config.sponsors.settings_available", return_value=True)
        )
        self.page.context.route(
            "https://2captcha.com/**", lambda route: route.fulfill(body="Test 2Captcha")
        )
        self.open("/settings/github")
        key_link = self.page.get_by_role("link", name="Get a 2Captcha key")
        with self.page.expect_popup() as popup:
            key_link.click()
        destination = "https://2captcha.com/?from=27506687"
        expect(popup.value).to_have_url(destination)
        popup.value.close()

        self.page.evaluate("window.open = () => null")
        key_link.click()
        expect(self.page).to_have_url(destination)

    def test_github_device_actions_copy_code_and_confirm_automatically(self):
        self.enterContext(
            patch("quasarr.api.config.sponsors.settings_available", return_value=True)
        )
        self.enterContext(
            patch(
                "quasarr.api.config.sponsors.DeviceFlow._post",
                side_effect=[
                    {
                        "device_code": "synthetic-device",
                        "user_code": "DEMO-1234",
                        "interval": 1,
                        "expires_in": 900,
                    },
                    {"error": "authorization_pending"},
                    {"access_token": "synthetic-token"},
                ],
            )
        )
        self.page.context.route(
            "https://github.com/login/device",
            lambda route: route.fulfill(body="Test GitHub sign-in"),
        )
        self.open("/settings/github")
        self.page.get_by_role("button", name="Sign in to GitHub").click()
        expect(self.page.locator("#github-device-code")).to_have_text("DEMO-1234")
        expect(
            self.page.get_by_role("button", name="Check authorization")
        ).to_have_count(0)
        self.page.evaluate("""() => {
            navigator.clipboard.writeText = async code => { window.copiedCode = code; };
        }""")
        self.page.get_by_role("button", name="Copy code").click()
        expect(self.page.locator("#github-copy-status")).to_have_text("Copied!")
        self.assertEqual(self.page.evaluate("window.copiedCode"), "DEMO-1234")
        expect(self.page).to_have_url(f"{self.base}/settings/github")

        link = self.page.get_by_role("link", name="Open GitHub")
        expect(link).to_have_attribute("target", "_blank")
        with self.page.expect_popup() as popup:
            link.click()
        expect(popup.value).to_have_url("https://github.com/login/device")
        popup.value.close()
        expect(self.page).to_have_url(f"{self.base}/settings/github")
        expect(self.page.locator("#github-device-code")).to_have_text("DEMO-1234")

        # The original tab confirms the connection on its own, without a manual check.
        expect(self.page.locator(".page-status")).to_contain_text(
            "Connected", timeout=8000
        )
        expect(self.page.locator("#github-device-code")).to_have_count(0)
        expect(
            self.page.get_by_role("button", name="Disconnect GitHub")
        ).to_be_visible()
        self.assertEqual(
            "synthetic-token", Config("SponsorsHelper").get("github_token")
        )

    def test_the_link_up_from_a_second_settings_page_skips_the_first(self):
        self.open("/settings")
        self.page.locator("#card-downloader").click()
        self.page.locator('a[href="/settings/radarr"]').click()
        expect(self.page).to_have_url(f"{self.base}/settings/radarr")
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(f"{self.base}/settings")

    def test_the_quasarr_tile_says_when_it_started_and_the_docs_are_a_row(self):
        self.values["started_at"] = time.time() - 3 * 3600
        self.open("/")
        expect(self.page.locator("#tile-quasarr #quasarr-uptime")).to_have_text(
            re.compile(r"^Started .*3 hours ago$")
        )
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator("#quasarr-uptime")).to_contain_text("Gestartet")
        docs = self.page.locator("#help-row")
        expect(docs).to_be_visible()
        expect(docs).to_have_attribute("href", "/help")
        self.assertEqual(
            "a.row", docs.evaluate("n => n.tagName.toLowerCase() + '.' + n.className")
        )
        # a row under the tiles, not a loose link: it sits inside a group list
        expect(self.page.locator(".group-list #help-row")).to_have_count(1)
        tiles = self.page.locator("#tiles").bounding_box()
        self.assertGreater(docs.bounding_box()["y"], tiles["y"] + tiles["height"])

    def test_the_pyload_script_opens_in_view_and_copies_with_and_without_clipboard_api(
        self,
    ):
        self.open("/settings/downloader?client=pyload")
        self.page.locator("#pyload-url").fill("http://pyload.invalid")
        with self.page.expect_popup() as popup:
            self.page.locator("#pyload-form .setup-alert a").click()
        expect(self.page.locator("#pyload-url")).to_have_value("http://pyload.invalid")
        guide = popup.value
        guide.select_option("#ui-language", "de")
        guide.set_viewport_size({"width": 390, "height": 800})
        # A reload would restore the scroll position instead of using the anchor.
        address = guide.url
        guide.goto("about:blank")
        guide.goto(address, wait_until="networkidle")
        script = guide.locator("#pyload-script")
        expect(script).to_be_visible()
        expect(guide.locator("#pyload-delete-script")).to_be_in_viewport()
        self.assertGreaterEqual(
            guide.locator("#pyload-delete-script").bounding_box()["y"],
            guide.locator(".app-bar").bounding_box()["height"],
        )
        status = guide.locator("#pyload-script-status")
        exact = script.text_content()
        # A plain HTTP address in the LAN has no clipboard API.
        for clipboard, copies, message in (
            (True, True, "Kopiert!"),
            (False, True, "Kopiert!"),
            (False, False, "Kopieren fehlgeschlagen"),
        ):
            with self.subTest(clipboard=clipboard, copies=copies):
                guide.evaluate(
                    """([clipboard, copies]) => {
                        window.copied = null;
                        Groups.note(document.getElementById('pyload-script-status'), '', '');
                        Object.defineProperty(navigator, 'clipboard',
                            {configurable: true, value: clipboard
                                ? {writeText: async text => { window.copied = text; }}
                                : undefined});
                        document.execCommand = () => {
                            if (copies) window.copied = getSelection().toString();
                            return copies;
                        };
                    }""",
                    [clipboard, copies],
                )
                guide.locator("#pyload-script-copy").click()
                expect(status).to_contain_text(message)
                if copies:
                    self.assertEqual(exact, guide.evaluate("window.copied"))
                else:
                    self.assertEqual(exact, guide.evaluate("getSelection().toString()"))

    # --- paging through the sections ---------------------------------------------------
    def test_pager_walks_the_sections_in_overview_order_without_wrapping(self):
        self.page.set_viewport_size({"width": 390, "height": 800})
        self.open(f"/settings/{SLUGS[0]}")
        pager = self.page.locator(".pager")
        expect(pager.locator(".pager-prev")).to_have_count(0)
        for index, slug in enumerate(SLUGS):
            expect(self.page).to_have_url(f"{self.base}/settings/{slug}")
            expect(pager.locator(".pager-pos")).to_have_text(
                f"{index + 1} of {len(SLUGS)}"
            )
            if index < len(SLUGS) - 1:
                box = pager.locator(".pager-next").bounding_box()
                self.assertGreaterEqual(box["height"], 44)
                # the pager closes the page, below the groups
                self.assertGreater(
                    box["y"],
                    self.page.locator(".group:visible").first.bounding_box()["y"],
                )
                pager.locator(".pager-next").click()
                expect(pager.locator(".pager-prev")).to_have_count(1)
            else:
                expect(pager.locator(".pager-next")).to_have_count(0)
        pager.locator(".pager-prev").click()
        expect(self.page).to_have_url(f"{self.base}/settings/{SLUGS[-2]}")
        # the neighbour is named by its section
        expect(pager.locator(".pager-next")).to_contain_text("Notifications")
        expect(pager.locator(".pager-prev")).to_contain_text("Link protection services")

    def test_the_header_keeps_only_the_back_link_and_one_status_line(self):
        self.open("/settings/downloader")
        expect(self.page.locator(".crumbs a")).to_have_count(1)
        expect(self.page.locator(".page-status")).to_have_count(1)
        expect(self.page.locator("button", has_text="Save")).to_have_count(0)

    # --- the overview of settings -------------------------------------------------------
    def test_overview_groups_sections_and_names_what_each_one_is(self):
        self.open("/settings")
        expect(self.page.locator(".group-title")).to_have_text(
            ["Your apps", "Connections", "Title lookup", "Downloads"]
        )
        expect(self.page.locator("#card-crypters")).to_contain_text(
            "Link protection services"
        )
        expect(self.page.locator("#card-crypters")).to_contain_text("All 4 used")
        expect(self.page.locator("#card-timeouts")).to_contain_text("Normal wait times")
        expect(self.page.locator("#card-flaresolverr")).to_have_count(0)
        expect(self.page.locator("#card-arr-connection .status-light")).to_have_count(0)

    # --- instant save: change, reload, still there ---------------------------------------
    def test_arr_connection_shows_the_steps_and_asks_before_a_new_key(self):
        self.open("/settings/arr-connection")
        expect(self.page.locator(".steps .row")).to_have_count(5)
        key = self.page.locator("#apiKeyInput")
        expect(key).to_have_attribute("type", "password")
        self.page.locator("#toggleKey").click()
        expect(key).to_have_attribute("type", "text")
        expect(key).to_have_value("synthetic-api-key")
        self.page.locator("#confirmRegenerateApiKey").click()
        self.page.locator(
            "#global-modal-buttons button", has_text="Create new key"
        ).click()
        # no countdown page: back on the same page, the new key shown once with Copy ready
        expect(self.page).to_have_url(f"{self.base}/settings/arr-connection")
        self.assertNotEqual("synthetic-api-key", Config("API").get("key"))
        expect(self.page.locator("#apiKeyInput")).to_have_attribute("type", "text")
        expect(self.page.locator("#apiKeyInput")).to_have_value(
            Config("API").get("key")
        )
        expect(self.page.locator("#copyKey")).to_be_focused()
        expect(self.page.locator("#arr-connection-status")).to_contain_text(
            "New API key"
        )
        self.page.reload()
        expect(self.page.locator("#apiKeyInput")).to_have_attribute("type", "password")

    def test_cancelling_a_new_key_returns_to_its_page(self):
        self.open("/regenerate-api-key")
        self.page.get_by_role("link", name="Cancel").click()
        expect(self.page).to_have_url(f"{self.base}/settings/arr-connection")
        self.assertEqual("synthetic-api-key", Config("API").get("key"))

    def test_downloader_switch_keeps_haul_token_out_of_the_page(self):
        self.enterContext(
            patch(
                "quasarr.downloads.backends.haul.validate_config",
                return_value=dict(
                    configured=True,
                    reachable=True,
                    ready=True,
                    reason="",
                    done_dir="/completed",
                ),
            )
        )
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.open("/settings/downloader")
        self.page.locator("#downloaders").get_by_role("link", name="Haul").click()
        self.page.fill("#haul-url", "https://haul.invalid")
        self.page.fill("#haul-token", "synthetic-haul-token")
        self.page.locator("#select-haul").click()
        expect(self.page.locator("#page-status")).to_contain_text("Haul connected")
        expect(self.page.locator("#haul-token")).to_have_value("")
        self.assertNotIn("synthetic-haul-token", self.page.content())
        self.assertEqual("haul", Config("Downloader").get("backend"))
        self.assertFalse(Config("JDownloader", create=False).get("user"))

        with patch.dict(
            self.values,
            haul_health=dict(
                configured=True, reachable=False, ready=False, reason="Haul unavailable"
            ),
        ):
            self.open("/")
            expect(self.page.locator("#tile-downloader .tile-title")).to_have_text(
                "Haul"
            )
            expect(self.page.locator("#tile-packages .tile-status")).to_have_text(
                "Downloader disconnected"
            )
        self.page.locator("#tile-downloader").click()
        expect(self.page).to_have_url(f"{self.base}/settings/downloader")

        self.page.locator("#downloaders").get_by_role(
            "link", name="JDownloader"
        ).click()
        expect(self.page.locator("#select-jdownloader")).to_be_disabled()
        self.page.fill("#jd-user", "sample@example.invalid")
        self.page.fill("#jd-pass", "sample")
        self.page.locator("#verifyJDCredentials").click()
        expect(self.page.locator("#jd-status")).to_have_text("Choose a device")
        expect(self.page.locator("#page-status")).to_contain_text("Haul connected")
        self.page.locator("#jd-devices label", has_text="pc").click()
        expect(self.page.locator("#jd-save-status")).to_have_text("Saved")
        expect(self.page.locator("#page-status")).to_contain_text("Haul connected")
        self.assertEqual("haul", Config("Downloader").get("backend"))

        self.page.fill("#jd-pass", "changed")
        expect(self.page.locator("#select-jdownloader")).to_be_disabled()
        self.page.locator("#verifyJDCredentials").click()
        expect(self.page.locator("#select-jdownloader")).to_be_enabled()
        self.page.locator("#select-jdownloader").click()
        expect(self.page.locator("#page-status")).to_contain_text("connected to pc")
        self.assertEqual("jdownloader", Config("Downloader").get("backend"))
        self.assertEqual("synthetic-haul-token", Config("Downloader").get("haul_token"))

    def test_downloaders_switch_by_keyboard_and_the_back_link_skips_them(self):
        self.open("/settings")
        self.page.locator("#card-downloader").click()
        for name in ("Haul", "pyLoad"):
            link = self.page.locator("#downloaders").get_by_role("link", name=name)
            link.focus()
            self.page.keyboard.press("Enter")
            expect(self.page.locator(".picker-head h3")).to_have_text(name)
            expect(self.page.locator("#downloaders [aria-current]")).to_have_text(name)
            expect(self.page.locator(".settings-body form")).to_have_count(1)
        expect(self.page.locator("#downloaders small")).to_have_text("In use")
        self.page.locator(".crumb-up").click()
        expect(self.page).to_have_url(f"{self.base}/settings")

    def test_pyload_form_selects_pyload_and_keeps_the_key_out_of_the_page(self):
        self.enterContext(
            patch(
                "quasarr.downloads.backends.pyload.validate_config",
                return_value=dict(
                    configured=True,
                    reachable=True,
                    ready=True,
                    reason="",
                    done_dir="/downloads",
                ),
            )
        )
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.open("/settings/downloader")
        self.page.locator("#downloaders").get_by_role("link", name="pyLoad").click()
        self.page.fill("#pyload-url", "http://pyload.invalid:8000")
        self.page.fill("#pyload-token", "pl_synthetic-key")
        self.page.locator("#select-pyload").click()
        expect(self.page.locator("#page-status")).to_contain_text("pyLoad connected")
        expect(self.page.locator("#pyload-token")).to_have_value("")
        self.assertNotIn("pl_synthetic-key", self.page.content())
        saved = Config("Downloader")
        self.assertEqual("pyload", saved.get("backend"))
        self.assertEqual("pl_synthetic-key", saved.get("pyload_token"))
        self.open("/")
        expect(self.page.locator("#tile-downloader .tile-title")).to_have_text("pyLoad")

    def test_jdownloader_connect_verifies_then_the_device_is_chosen_in_place(self):
        self.open("/settings/downloader")
        expect(self.page.locator("#page-status")).to_contain_text("not set up")
        expect(self.page.locator("#page-status .status-light")).to_have_class(
            "status-light warn"
        )
        self.page.fill("#jd-user", "me@example.invalid")
        self.page.fill("#jd-pass", "secret")
        self.page.locator("#verifyJDCredentials").click()
        expect(self.page.locator("#jd-device-section")).to_be_visible()
        # no device chosen yet: amber "Choose a device" and the focus is in the device group
        expect(self.page.locator("#page-status")).to_contain_text("Choose a device")
        expect(self.page.locator("#page-status .status-light")).to_have_class(
            "status-light warn"
        )
        expect(self.page.locator("#jd-devices input").first).to_be_focused()
        expect(self.page.locator("#jd-device-section")).to_contain_text(
            "Quasarr sends downloads to this device"
        )
        self.page.locator("#jd-devices label", has_text="pc").click()
        expect(self.page.locator("#page-status")).to_contain_text("connected to pc")
        expect(self.page.locator("#jd-devices input:checked")).to_have_value("pc")
        config = Config("JDownloader")
        self.assertEqual(
            ("me@example.invalid", "secret", "pc"),
            (config.get("user"), config.get("password"), config.get("device")),
        )

    def test_jdownloader_disconnects_beside_another_downloader_with_undo(self):
        account = {"user": "sample@example.invalid", "password": "p", "device": "pc"}
        Config("JDownloader").save_many(account)
        Config("Downloader").save("backend", "jdownloader")
        page = f"{self.base}/settings/downloader?client=jdownloader"
        self.page.goto(page)
        expect(self.page.locator("#jdClearBtn")).to_have_count(0)
        Config("Downloader").save("backend", "haul")
        self.page.goto(page)
        self.page.locator("#jdClearBtn").click()
        expect(self.page.locator("#jdClearBtn")).to_be_hidden()
        expect(self.page.locator("#jd-user")).to_have_value("")
        expect(self.page.locator("#select-jdownloader")).to_be_disabled()
        self.assertFalse(any(Config("JDownloader").get_many(account).values()))
        # JDownloader is often switched off by now
        with patch.object(shared_state, "set_device", return_value=False):
            self.page.get_by_role("button", name="Undo").click()
            expect(self.page.locator("#jdClearBtn")).to_be_visible()
        expect(self.page.locator("#jd-user")).to_have_value(account["user"])
        self.assertEqual(account, Config("JDownloader").get_many(account))

    def test_radarr_and_sonarr_connect_and_disconnect_with_undo(self):
        for name in ("radarr", "sonarr"):
            title = name.capitalize()
            self.open(f"/settings/{name}")
            expect(self.page.locator(f"#{name}ClearBtn")).to_be_hidden()
            self.page.fill(f"#{name}Url", f"http://{name}.invalid:7878")
            self.page.fill(f"#{name}ApiKey", "synthetic-key")
            self.page.locator(f"#{name}SaveBtn").click()
            expect(self.page.locator(f"#{name}-save-status")).to_have_text("Saved")
            expect(self.page.locator("#page-status")).to_contain_text("Connected")
            self.assertEqual(f"http://{name}.invalid:7878", Config(title).get("url"))
            self.page.locator(f"#{name}ClearBtn").click()
            # no confirmation: the undo toast is the way back
            expect(self.page.locator("#undo-toast")).to_contain_text(
                f"{title} disconnected"
            )
            expect(self.page.locator("#page-status")).to_contain_text("Not needed")
            self.assertEqual("", Config(title).get("url") or "")
            self.page.locator("#undo-toast button").click()
            expect(self.page.locator(f"#{name}Url")).to_have_value(
                f"http://{name}.invalid:7878"
            )
            expect(self.page.locator("#page-status")).to_contain_text("Connected")
            self.assertEqual(f"http://{name}.invalid:7878", Config(title).get("url"))
        self.assertEqual(
            ["Radarr", "Radarr", "Sonarr", "Sonarr"],
            [name for name, *_ in self.verified],
        )

    def test_a_refused_connection_keeps_the_values_and_says_why(self):
        self.enterContext(
            patch(
                "quasarr.storage.setup.radarr._verify_credentials",
                lambda *_: (
                    False,
                    "Radarr connection failed. Verify the URL & API key.",
                ),
            )
        )
        self.open("/settings/radarr")
        self.page.fill("#radarrUrl", "http://radarr.invalid:7878")
        self.page.fill("#radarrApiKey", "wrong")
        self.page.locator("#radarrSaveBtn").click()
        expect(self.page.locator("#radarr-save-status")).to_contain_text(
            "connection failed"
        )
        expect(self.page.locator("#radarrUrl")).to_have_value(
            "http://radarr.invalid:7878"
        )
        self.assertEqual("", Config("Radarr").get("url") or "")

    def test_crypter_switch_saves_on_change_and_survives_a_reload(self):
        key = next(iter(LINK_PROTECTION_NAMES))
        total = len(LINK_PROTECTION_NAMES)
        self.open("/settings/crypters")
        expect(self.page.locator("#page-status")).to_contain_text(f"All {total} used")
        self.page.locator(f"#crypter-enabled-{key}").evaluate("input => input.click()")
        expect(self.page.locator("#crypter-status")).to_have_text("Saved")
        expect(self.page.locator("#page-status")).to_contain_text(
            f"{total - 1} of {total} used"
        )
        self.assertFalse(self.values["crypters_enabled"][key])
        self.open("/settings/crypters")
        expect(self.page.locator(f"#crypter-enabled-{key}")).not_to_be_checked()

    def test_the_saved_note_fades_after_two_seconds(self):
        self.open("/settings/crypters")
        key = next(iter(LINK_PROTECTION_NAMES))
        self.page.locator(f"#crypter-enabled-{key}").evaluate("input => input.click()")
        note = self.page.locator("#crypter-status")
        expect(note).to_have_text("Saved")
        self.assertEqual("polite", note.get_attribute("aria-live"))
        expect(note).to_have_text("", timeout=4000)

    def test_slow_sites_save_on_change_and_survive_a_reload(self):
        self.open("/settings/timeouts")
        expect(self.page.locator("#page-status")).to_contain_text("Normal wait times")
        # the task, not "... Timeout", and what Slow mode does to its seconds
        expect(self.page.locator("#page-status .status-light")).to_have_count(0)
        row = self.page.locator('label.row[for="timeout-slow-search"]')
        expect(row).to_contain_text("Searching")
        expect(row).to_contain_text("15 s → 45 s")
        expect(self.page.locator("main")).not_to_contain_text("Timeout")
        self.page.locator("#timeout-slow-search").evaluate("input => input.click()")
        expect(self.page.locator("#timeout-slow-mode-status")).to_have_text("Saved")
        expect(self.page.locator("#page-status")).to_contain_text(
            "Longer for searching"
        )
        self.assertTrue(self.values["timeout_slow_mode"]["search"])
        self.open("/settings/timeouts")
        expect(self.page.locator("#timeout-slow-search")).to_be_checked()

    def test_notification_channel_is_tested_then_kept_and_gets_event_switches(self):
        self.open("/settings/notifications")
        expect(self.page.locator("#page-status")).to_contain_text("Off")
        expect(self.page.locator("#events-discord")).to_be_hidden()
        expect(self.page.locator("#panel-discord")).to_be_hidden()
        self.page.locator("#channel-discord").click()
        self.page.fill("#notification-discord-webhook", DISCORD)
        self.page.locator("#test-discord").click()
        expect(self.page.locator("#notification-discord-status")).to_be_visible()
        expect(self.page.locator("#page-status")).to_contain_text("Discord on")
        expect(self.page.locator("#events-discord")).to_be_visible()
        self.assertEqual(DISCORD, Config("Notifications").get("discord_webhook"))
        # one switch per event; silent delivery is its own group of the events that are on
        case = self.page.locator("#events-discord .row").first
        expect(case.locator("input[type=checkbox]")).to_have_count(1)
        key = case.locator("input").get_attribute("id")[len("notif-discord-") :]
        expect(self.page.locator("#silent-discord")).to_be_visible()
        silent = self.page.locator(f"#silent-row-discord-{key}")
        expect(silent).to_be_visible()
        case.locator("input[type=checkbox]").evaluate("input => input.click()")
        expect(silent).to_be_hidden()
        expect(self.page.locator("#notification-save-status")).to_have_text("Saved")
        self.open("/settings/notifications")
        expect(self.page.locator(f"#silent-row-discord-{key}")).to_be_hidden()
        # a channel that was never set up shows no events
        expect(self.page.locator("#events-telegram")).to_be_hidden()

    def test_a_failed_test_does_not_keep_the_values(self):
        self.delivered = False
        self.open("/settings/notifications")
        self.page.locator("#channel-discord").click()
        self.page.fill("#notification-discord-webhook", DISCORD)
        self.page.locator("#test-discord").click()
        expect(self.page.locator("#notification-discord-status")).to_contain_text(
            "Failed"
        )
        self.assertEqual("", Config("Notifications").get("discord_webhook") or "")
        expect(self.page.locator("#events-discord")).to_be_hidden()

    def test_removing_a_channel_is_undone_from_the_toast(self):
        self.open("/settings/notifications")
        self.page.locator("#channel-discord").click()
        self.page.fill("#notification-discord-webhook", DISCORD)
        self.page.locator("#test-discord").click()
        expect(self.page.locator("#events-discord")).to_be_visible()
        self.page.locator("#clear-discord").click()
        expect(self.page.locator("#undo-toast")).to_contain_text("Discord removed")
        self.assertEqual("", Config("Notifications").get("discord_webhook") or "")
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#events-discord")).to_be_visible()
        self.assertEqual(DISCORD, Config("Notifications").get("discord_webhook"))

    # --- old links, language and appearance ----------------------------------------------
    def test_old_overview_anchors_lead_to_the_new_pages(self):
        for old, page, field in (
            ("arrDetails", "radarr", "#radarrUrl"),
            ("jdDetails", "downloader?client=jdownloader", "#jd-user"),
            (
                "crypterDetails",
                "crypters",
                "#crypter-enabled-" + next(iter(LINK_PROTECTION_NAMES)),
            ),
            ("notificationsDetails", "notifications", "#channel-discord"),
            ("sonarrUrl", "sonarr", "#sonarrUrl"),
        ):
            with self.subTest(old=old):
                self.open(f"/#{old}")
                expect(self.page).to_have_url(f"{self.base}/settings/{page}#{old}")
                expect(self.page.locator(field)).to_be_visible()

    def test_a_missing_service_links_straight_to_its_field(self):
        self.open("/settings/radarr#radarrUrl")
        expect(self.page.locator("#radarrUrl")).to_be_focused()

    def test_german_is_applied_to_board_pages_and_status_lines(self):
        self.open("/settings")
        self.page.select_option("#ui-language", "de")
        expect(self.page.locator(".dash-title")).to_have_text("Einstellungen")
        expect(self.page.locator("#card-downloader .card-status")).to_have_text(
            "Nicht eingerichtet"
        )
        expect(self.page.locator("#card-timeouts .card-status")).to_have_text(
            "Normale Wartezeiten"
        )
        expect(self.page.locator(".group-title").first).to_have_text("Deine Apps")
        self.page.locator("#card-crypters").click()
        expect(self.page.locator(".crumb-up")).to_contain_text("Einstellungen")
        expect(self.page.locator("#page-status")).to_contain_text("genutzt")
        self.page.locator(
            "#crypter-enabled-" + next(iter(LINK_PROTECTION_NAMES))
        ).evaluate("input => input.click()")
        expect(self.page.locator("#crypter-status")).to_have_text("Gespeichert")
        self.open("/")
        expect(self.page.locator("#tile-downloader .tile-status")).to_have_text(
            "Nicht eingerichtet"
        )
        expect(self.page.locator("#tile-captchas .tile-status")).to_have_text(
            "Nichts offen"
        )

    def test_dark_scheme_and_reduced_motion_still_fit(self):
        self.page.emulate_media(color_scheme="dark", reduced_motion="reduce")
        for width in (390, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            for name, path in (
                ("settings", "/settings"),
                ("notifications", "/settings/notifications"),
            ):
                self.open(path)
                self.no_sideways_scroll(f"{name} dark at {width}")
                self.shot(f"{name}-dark", width)

    def test_rows_are_44px_tall_on_a_phone(self):
        self.page.set_viewport_size({"width": 390, "height": 800})
        self.open("/settings")
        heights = self.page.locator("#settings-board a.row").evaluate_all(
            "rows => rows.map(row => row.getBoundingClientRect().height)"
        )
        self.assertTrue(heights and min(heights) >= 44, heights)

    # --- fixes from review: one queue, last confirmed, forms, locks ----------------------
    def test_a_test_in_flight_keeps_the_event_switches_still_and_the_webhook_saved(
        self,
    ):
        self.open("/settings/notifications")
        self.page.locator("#channel-discord").click()
        self.page.fill("#notification-discord-webhook", DISCORD)
        self.page.locator("#test-discord").click()
        expect(self.page.locator("#events-discord")).to_be_visible()
        first = self.page.locator("#events-discord input[role=switch]").first
        # one test at a time with the switches: a second save cannot overwrite the channel
        self.delay = 1.2
        self.page.locator("#test-discord").click()
        expect(first).to_be_disabled()
        expect(first).to_be_enabled(timeout=6000)
        self.assertEqual(DISCORD, Config("Notifications").get("discord_webhook"))
        first.evaluate("input => input.click()")
        expect(self.page.locator("#notification-save-status")).to_have_text("Saved")
        self.assertEqual(DISCORD, Config("Notifications").get("discord_webhook"))

    def test_typed_channel_values_say_they_are_not_saved(self):
        self.open("/settings/notifications")
        self.page.locator("#channel-discord").click()
        self.page.fill("#notification-discord-webhook", DISCORD)
        expect(self.page.locator("#notification-discord-status")).to_contain_text(
            "Not saved"
        )
        self.page.fill("#notification-discord-webhook", "")
        expect(self.page.locator("#notification-discord-status")).to_have_text("")

    def test_a_failed_switch_goes_back_to_what_was_last_confirmed(self):
        self.open("/settings/crypters")
        keys = list(LINK_PROTECTION_NAMES)
        first, second = (
            self.page.locator(f"#crypter-enabled-{key}") for key in keys[:2]
        )
        calls = []
        refuse = [1]

        def answer(route):
            calls.append(route.request.post_data)
            if refuse[0]:
                refuse[0] -= 1
                route.fulfill(
                    status=500,
                    content_type="application/json",
                    body='{"success": false, "message": "Synthetic failure"}',
                )
            else:
                route.continue_()

        self.page.route("**/api/crypters/settings", answer)
        # one switch, one failure: back to on, not flipped by a second guess
        first.evaluate("input => input.click()")
        expect(self.page.locator("#crypter-status")).to_contain_text(
            "Synthetic failure"
        )
        expect(first).to_be_checked()
        self.assertEqual(1, len(calls))
        # two quick changes while the first save is still out: the newest answer decides
        calls.clear()
        refuse[0] = 1
        first.evaluate(
            """input => {
            input.click();
            document.getElementById('crypter-enabled-%s').click();
        }"""
            % keys[1]
        )
        expect(self.page.locator("#crypter-status")).to_have_text("Saved", timeout=6000)
        expect(first).not_to_be_checked()
        expect(second).not_to_be_checked()
        self.assertEqual(2, len(calls))
        stored = self.values["crypters_enabled"]
        self.assertFalse(stored[keys[0]])
        self.assertFalse(stored[keys[1]])
        # the two refused saves are the point of this test
        self.problems[:] = [p for p in self.problems if "500" not in p]

    def test_connect_with_both_fields_empty_says_what_to_enter(self):
        self.open("/settings/radarr")
        requests = []
        self.page.on(
            "request", lambda r: "/api/radarr/settings" in r.url and requests.append(r)
        )
        self.page.locator("#radarrSaveBtn").click()
        expect(self.page.locator("#radarr-save-status")).to_have_text(
            "Enter the URL and API key"
        )
        self.assertEqual([], requests)

    def test_enter_in_a_credential_field_connects(self):
        self.open("/settings/sonarr")
        self.page.fill("#sonarrUrl", "http://sonarr.invalid:8989")
        self.page.fill("#sonarrApiKey", "synthetic-key")
        self.page.press("#sonarrApiKey", "Enter")
        expect(self.page.locator("#sonarr-save-status")).to_have_text("Saved")
        self.assertEqual(
            [("Sonarr", "http://sonarr.invalid:8989", "synthetic-key")], self.verified
        )
        self.assertEqual("http://sonarr.invalid:8989", Config("Sonarr").get("url"))

    def test_disconnect_is_not_offered_while_sites_need_the_service(self):
        sites = {
            "sites": [
                {"key": "AT", "name": "AT", "missing": [], "requires": ["Radarr"]},
                {"key": "BY", "name": "BY", "missing": [], "requires": ["Sonarr"]},
            ]
        }
        with patch("quasarr.api.config.pages.sites_overview", return_value=sites):
            self.open("/settings/radarr")
            self.page.fill("#radarrUrl", "http://radarr.invalid:7878")
            self.page.fill("#radarrApiKey", "synthetic-key")
            self.page.locator("#radarrSaveBtn").click()
            expect(self.page.locator("#radarr-save-status")).to_have_text("Saved")
            # the row stays, off, with the reason under it
            expect(self.page.locator("#radarrClearBtn")).to_be_visible()
            expect(self.page.locator("#radarrClearBtn")).to_be_disabled()
            expect(self.page.locator(".group.locked")).to_contain_text(
                "Remove AT first. They need Radarr."
            )
            self.open("/settings/sonarr")
            expect(self.page.locator(".group.locked")).to_be_hidden()

    def test_a_keyboard_disconnect_puts_focus_on_undo_and_it_waits_for_the_pointer(
        self,
    ):
        self.page.clock.install()
        self.open("/settings/radarr")
        self.page.fill("#radarrUrl", "http://radarr.invalid:7878")
        self.page.fill("#radarrApiKey", "synthetic-key")
        self.page.locator("#radarrSaveBtn").click()
        expect(self.page.locator("#radarrClearBtn")).to_be_visible()
        self.page.locator("#radarrClearBtn").focus()
        self.page.keyboard.press("Enter")
        toast = self.page.locator("#undo-toast")
        expect(toast).to_be_visible()
        expect(self.page.locator("#undo-toast button")).to_be_focused()
        # the live region was there from the start and carries the words
        live = self.page.locator("#groups-live")
        expect(live).to_have_attribute("role", "status")
        expect(live).to_contain_text("Radarr disconnected")
        # it stays while the pointer rests on it
        toast.hover()
        self.page.clock.run_for(12000)
        expect(toast).to_be_visible()
        self.page.mouse.move(5, 5)
        self.page.locator("#undo-toast button").blur()
        self.page.clock.run_for(12000)
        expect(toast).to_be_hidden()

    def test_jdownloader_lists_its_devices_when_connected_and_switches_without_connect(
        self,
    ):
        Config("JDownloader").save("user", "me@example.invalid")
        Config("JDownloader").save("password", "secret")
        Config("JDownloader").save("device", "box")
        self.values["device"] = object()
        with patch(
            "quasarr.api.jdownloader.get_jdownloader_status",
            create=True,
        ):
            pass
        self.open("/settings/downloader")
        expect(self.page.locator("#jd-device-section")).to_be_visible()
        expect(self.page.locator("#jd-devices input:checked")).to_have_value("box")
        self.page.locator("#jd-devices label", has_text="pc").click()
        expect(self.page.locator("#jd-save-status")).to_have_text("Saved")
        expect(self.page.locator("#jd-devices input:checked")).to_have_value("pc")
        self.assertEqual("pc", Config("JDownloader").get("device"))

    def test_credentials_are_forms_and_switches_are_switches(self):
        self.open("/settings/crypters")
        switches = self.page.locator(".switch input")
        expect(switches).to_have_count(len(LINK_PROTECTION_NAMES))
        first = switches.first
        expect(first).to_have_attribute("role", "switch")
        expect(first).to_have_attribute("aria-checked", "true")
        first.evaluate("input => input.click()")
        expect(first).to_have_attribute("aria-checked", "false")
        self.open("/settings/notifications")
        silent = self.page.locator("#silent-discord input[id$=-silent]").first
        label = silent.get_attribute("aria-labelledby")
        self.assertEqual(2, len(label.split()))
        self.assertTrue(label.startswith("silent-title-discord "))
        self.page.locator("#channel-discord").click()
        expect(self.page.locator("form#panel-discord")).to_be_visible()

    def add_a_site(self):
        key = sorted(get_template_keys())[0]
        Config("Hostnames").save(key, "site.invalid")

    def test_every_list_page_starts_at_the_same_edge_and_width(self):
        self.add_a_site()
        edges = {}
        for path in ("/settings", "/settings/radarr", "/sites"):
            self.open(path)
            self.page.locator(".inner h2, .inner .page-title").first.wait_for()
            edges[path] = self.page.evaluate(
                "() => { const r = document.querySelector('.inner').getBoundingClientRect();"
                " return [Math.round(r.left), Math.round(r.width)]; }"
            )
        self.assertEqual(1, len({tuple(v) for v in edges.values()}), edges)

    def test_one_status_light_and_one_warn_colour_everywhere(self):
        self.add_a_site()
        self.open("/sites")
        self.page.locator("#add-button").wait_for()
        expect(self.page.locator(".light")).to_have_count(0)
        self.assertEqual(
            "rgb(143, 86, 0)",
            self.page.evaluate(
                "() => { const e = document.createElement('i'); e.className = 'status-light warn';"
                " document.body.append(e); return getComputedStyle(e).backgroundColor; }"
            ),
        )

    def test_phone_targets_reach_44px(self):
        self.page.set_viewport_size({"width": 390, "height": 800})
        probe = """() => {
            const small = [];
            for (const el of document.querySelectorAll('main a, main button, main input:not([type=hidden]), main select, main summary, .inner a, .inner button, .inner input:not([type=hidden])')) {
                const box = el.getBoundingClientRect();
                if (!box.width || !box.height || el.closest('[hidden], .sr-only, .switch, .group-foot') || (el.closest('p') && !el.closest('.fix-text'))) continue;
                if (el.matches('input[type=checkbox], input[type=radio]')) continue;
                if (box.height < 43.5) small.push((el.id || el.className || el.tagName) + ':' + Math.round(box.height));
            }
            return small;
        }"""
        self.add_a_site()
        key = sorted(get_template_keys())[0].upper()
        pages = ["/", "/settings", "/sites", f"/sites/{key}"] + [
            f"/settings/{slug}" for slug in SLUGS
        ]
        for path in pages:
            self.open(path)
            if path.startswith("/sites"):
                self.page.wait_for_timeout(800)
            self.assertEqual([], self.page.evaluate(probe), path)

    def test_translated_labels_fit_360px_without_breaking_words(self):
        self.page.set_viewport_size({"width": 360, "height": 800})
        # a set-up channel shows its event list and the silent list
        Config("Notifications").save("discord_webhook", DISCORD)
        probe = """() => [...document.querySelectorAll('.row-label, .pager a, .row-value, .row-sub-text')]
            .filter(el => el.getBoundingClientRect().width && el.scrollWidth > el.clientWidth + 1)
            .map(el => el.textContent.trim().slice(0, 30)).concat(
              [...document.querySelectorAll('.row-label')].filter(el => getComputedStyle(el).overflowWrap !== 'normal').map(el => 'wrap:' + el.textContent.trim().slice(0, 20)))"""
        for code in LANGUAGES:
            self.open("/settings")
            self.page.evaluate(
                "code => localStorage.setItem('quasarr.ui.language', code)", code
            )
            for path in (
                "/settings",
                "/settings/crypters",
                "/settings/timeouts",
                "/settings/notifications",
            ):
                self.open(path)
                self.page.wait_for_function(
                    "code => document.documentElement.lang === code", arg=code
                )
                self.assertEqual([], self.page.evaluate(probe), (code, path))
                self.no_sideways_scroll(f"{path} in {code} at 360")
                if code == "de":
                    self.shot("de" + path.replace("/", "-"), 360)

    # --- final review: undo that keeps the rest, merged toasts, secrets, labels ----------
    def set_up_channel(self, provider, values):
        self.page.locator(f"#channel-{provider}").click()
        for field, value in values.items():
            self.page.fill(f"#notification-{field}", value)
        self.page.locator(f"#test-{provider}").click()
        expect(self.page.locator(f"#events-{provider}")).to_be_visible()

    def test_undoing_a_removed_channel_keeps_the_channel_set_up_since(self):
        self.open("/settings/notifications")
        self.set_up_channel("discord", {"discord-webhook": DISCORD})
        self.page.locator("#clear-discord").click()
        expect(self.page.locator("#undo-toast")).to_contain_text("Discord removed")
        self.set_up_channel(
            "telegram",
            {"telegram-token": TELEGRAM, "telegram-chat-id": "424242"},
        )
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#events-discord")).to_be_visible()
        stored = Config("Notifications")
        self.assertEqual(DISCORD, stored.get("discord_webhook"))
        self.assertEqual(TELEGRAM, stored.get("telegram_bot_token"))
        self.assertEqual("424242", stored.get("telegram_chat_id"))
        self.open("/settings/notifications")
        expect(self.page.locator("#events-discord")).to_be_visible()
        expect(self.page.locator("#events-telegram")).to_be_visible()

    def test_two_removals_share_one_toast_and_one_undo_takes_back_both(self):
        self.open("/settings/notifications")
        self.set_up_channel("discord", {"discord-webhook": DISCORD})
        self.set_up_channel(
            "telegram",
            {"telegram-token": TELEGRAM, "telegram-chat-id": "424242"},
        )
        self.page.locator("#clear-discord").click()
        self.page.locator("#clear-telegram").click()
        toast = self.page.locator("#undo-toast")
        expect(toast).to_contain_text("Discord removed")
        expect(toast).to_contain_text("Telegram removed")
        expect(self.page.locator("#undo-toast button")).to_have_count(1)
        self.assertEqual("", Config("Notifications").get("discord_webhook") or "")
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#events-discord")).to_be_visible()
        expect(self.page.locator("#events-telegram")).to_be_visible()
        self.assertEqual(DISCORD, Config("Notifications").get("discord_webhook"))
        self.assertEqual("424242", Config("Notifications").get("telegram_chat_id"))

    def test_an_undo_that_fails_says_so(self):
        self.open("/settings/notifications")
        self.set_up_channel("discord", {"discord-webhook": DISCORD})
        self.page.locator("#clear-discord").click()
        expect(self.page.locator("#undo-toast")).to_contain_text("Discord removed")
        self.page.route(
            "**/api/notifications/settings",
            lambda route: route.fulfill(
                status=500,
                content_type="application/json",
                body='{"success": false, "message": "Synthetic failure"}',
            ),
        )
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#undo-toast")).to_contain_text(
            "Undo failed for Discord: Synthetic failure"
        )
        self.problems[:] = [p for p in self.problems if "500" not in p]

    def test_secrets_are_masked_until_shown_and_examples_are_not_placeholders(self):
        self.open("/settings/notifications")
        self.page.locator("#channel-discord").click()
        field = self.page.locator("#notification-discord-webhook")
        # drawn masked, not a password field: the browser offers no generated password
        expect(field).to_have_attribute("type", "text")
        expect(field).to_have_class(re.compile(r"\bmasked\b"))
        expect(field).to_have_attribute("autocomplete", "off")
        self.assertEqual("", field.get_attribute("placeholder") or "")
        expect(self.page.locator("#panel-discord .field-example")).to_contain_text(
            "Example: https://discord.com/api/webhooks/"
        )
        reveal = self.page.locator('[data-reveal="notification-discord-webhook"]')
        reveal.click()
        expect(field).not_to_have_class(re.compile(r"\bmasked\b"))
        reveal.click()
        expect(field).to_have_class(re.compile(r"\bmasked\b"))
        self.page.fill("#notification-discord-webhook", DISCORD)
        # the masking is drawn by the browser
        self.assertIn(
            "disc",
            field.evaluate(
                "e => getComputedStyle(e).webkitTextSecurity || getComputedStyle(e).getPropertyValue('-webkit-text-security')"
            ),
        )
        self.open("/settings/radarr")
        expect(self.page.locator("#radarrApiKey")).to_have_class(
            re.compile(r"\bmasked\b")
        )
        self.page.locator('[data-reveal="radarrApiKey"]').click()
        expect(self.page.locator("#radarrApiKey")).not_to_have_class(
            re.compile(r"\bmasked\b")
        )

    def test_connect_reads_test_connection_while_nothing_changed(self):
        self.open("/settings/radarr")
        button = self.page.locator("#radarrSaveBtn")
        expect(button).to_have_text("Connect")
        self.page.fill("#radarrUrl", "http://radarr.invalid:7878")
        self.page.fill("#radarrApiKey", "synthetic-key")
        button.click()
        expect(self.page.locator("#radarr-save-status")).to_have_text("Saved")
        expect(button).to_have_text("Test connection")
        self.page.fill("#radarrUrl", "http://radarr.invalid:7879")
        expect(button).to_have_text("Connect")
        self.page.fill("#radarrUrl", "http://radarr.invalid:7878")
        expect(button).to_have_text("Test connection")
        self.open("/settings/radarr")
        expect(self.page.locator("#radarrSaveBtn")).to_have_text("Test connection")

    def test_jdownloader_devices_are_radios_the_arrow_keys_move(self):
        Config("JDownloader").save("user", "me@example.invalid")
        Config("JDownloader").save("password", "secret")
        Config("JDownloader").save("device", "box")
        self.values["device"] = object()
        self.open("/settings/downloader")
        box = self.page.locator('#jd-devices input[value="box"]')
        expect(box).to_be_checked()
        box.focus()
        self.page.keyboard.press("ArrowDown")
        expect(self.page.locator('#jd-devices input[value="pc"]')).to_be_checked()
        expect(self.page.locator("#jd-save-status")).to_have_text("Saved")
        self.assertEqual("pc", Config("JDownloader").get("device"))

    # --- last review round --------------------------------------------------------------
    def test_a_device_that_cannot_be_saved_goes_back_to_the_confirmed_one(self):
        Config("JDownloader").save("user", "me@example.invalid")
        Config("JDownloader").save("password", "secret")
        Config("JDownloader").save("device", "box")
        self.values["device"] = object()
        self.open("/settings/downloader")
        expect(self.page.locator('#jd-devices input[value="box"]')).to_be_checked()
        self.page.route(
            "**/api/jdownloader/save",
            lambda route: route.fulfill(
                status=500,
                content_type="application/json",
                body='{"success": false, "message": "Synthetic failure"}',
            ),
        )
        self.page.locator("#jd-devices label", has_text="pc").click()
        expect(self.page.locator("#jd-save-status")).to_contain_text(
            "Synthetic failure"
        )
        expect(self.page.locator('#jd-devices input[value="box"]')).to_be_checked()
        self.assertEqual("box", Config("JDownloader").get("device"))
        self.problems[:] = [p for p in self.problems if "500" not in p]

    def test_many_merged_toasts_become_a_count_and_undo_takes_back_every_one(self):
        self.open("/settings")
        self.page.evaluate(
            """() => {
                window.undone = [];
                for (const name of ['A', 'B', 'C', 'D', 'E', 'F']) {
                    Groups.toast('{name} removed', {name}, () => window.undone.push(name));
                }
            }"""
        )
        expect(self.page.locator("#undo-toast > span")).to_have_text("6 changes")
        self.page.locator("#undo-toast button").click()
        self.assertEqual(
            ["F", "E", "D", "C", "B", "A"], self.page.evaluate("window.undone")
        )

    def test_a_merged_undo_that_fails_names_what_failed(self):
        self.open("/settings")
        self.page.evaluate(
            """() => {
                Groups.toast('{name} removed', {name: 'Discord'}, () => {});
                Groups.toast('{name} removed', {name: 'Telegram'}, () => ({error: 'Synthetic'}));
            }"""
        )
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#undo-toast")).to_contain_text(
            "Undo failed for Telegram: Synthetic"
        )
        self.page.evaluate(
            """() => {
                Groups.toast('{name} removed', {name: 'Discord'}, () => { throw new Error('one'); });
                Groups.toast('{name} removed', {name: 'Telegram'}, () => ({error: 'two'}));
            }"""
        )
        self.page.locator("#undo-toast button").click()
        expect(self.page.locator("#undo-toast")).to_contain_text(
            "Undo failed: Telegram: two; Discord: one"
        )


class SettingsWebKitSmoke(SettingsLiveTests):
    """The same harness on WebKit, for what Safari does differently: instant save and undo."""

    browser_name = "webkit"


for _name in dir(SettingsLiveTests):
    if _name.startswith("test_") and _name not in {
        "test_slow_sites_save_on_change_and_survive_a_reload",
        "test_a_failed_switch_goes_back_to_what_was_last_confirmed",
        "test_radarr_and_sonarr_connect_and_disconnect_with_undo",
        "test_removing_a_channel_is_undone_from_the_toast",
        "test_two_removals_share_one_toast_and_one_undo_takes_back_both",
        "test_secrets_are_masked_until_shown_and_examples_are_not_placeholders",
        "test_desktop_language_picker_keeps_space_for_the_globe",
    }:
        setattr(SettingsWebKitSmoke, _name, None)


if __name__ == "__main__":
    unittest.main()
