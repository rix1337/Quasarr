"""Overview dashboard, settings board and settings pages through the production router."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from quasarr.api import create_app
from quasarr.constants import LINK_PROTECTION_NAMES
from quasarr.providers import auth, shared_state, web_server
from quasarr.search.sources.templates import get_template_keys
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase
from quasarr.web.settings import SECTIONS, SLUGS, settings_status

# one element each page must carry: the controls that moved there keep their ids
CONTROLS = {
    "arr-connection": "apiKeyInput",
    "downloader": "verifyJDCredentials",
    "radarr": "radarrSaveBtn",
    "sonarr": "sonarrSaveBtn",
    "crypters": "crypter-enabled-" + next(iter(LINK_PROTECTION_NAMES)),
    "notifications": "channel-discord",
    "timeouts": "timeout-slow-search",
}


class SettingsPageTests(unittest.TestCase):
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
            "device": None,
        }
        self.enterContext(patch.object(shared_state, "values", self.values))
        self.enterContext(patch.object(shared_state, "lock", None))
        self.enterContext(patch.object(auth, "_AUTH_USER", ""))
        self.enterContext(patch.object(auth, "_AUTH_PASS", ""))
        Config("API").save("key", "synthetic-api-key")
        for target, replacement in (
            ("quasarr.storage.setup.radarr.is_radarr_configured", lambda *_: False),
            ("quasarr.storage.setup.sonarr.is_sonarr_configured", lambda *_: False),
            ("quasarr.providers.utils.is_browser_solver_available", lambda *_: False),
        ):
            self.enterContext(patch(target, replacement))
        app = create_app()
        app.catchall = False
        self.server = web_server.Server()
        self.server.routes = (app, Event(), False)

    def call(self, path, key=None):
        env = {}
        setup_testing_defaults(env)
        path, _, query = path.partition("?")
        env["QUERY_STRING"] = query
        env["PATH_INFO"] = path
        env["REQUEST_METHOD"] = "GET"
        if key:
            env["HTTP_X_API_KEY"] = key
        headers = {}

        def start(status, fields, *args):
            headers.update(fields)
            headers["status"] = int(status.split()[0])

        body = b"".join(self.server(env, start)).decode()
        return headers, body

    def test_the_board_has_one_card_per_section_linking_to_its_page(self):
        headers, body = self.call("/settings")
        self.assertEqual(200, headers["status"])
        cards = re.findall(r'<a class="row" id="card-([\w-]+)" href="([^"]+)"', body)
        expected = [(slug, f"/settings/{slug}") for slug in SLUGS]
        expected.insert(2, ("github", "/settings/github"))
        self.assertEqual(expected, cards)
        self.assertEqual(7, len(SECTIONS))
        self.assertIn('id="card-downloader"', body)
        self.assertEqual(len(SLUGS) + 1, body.count('class="card-status"'))
        github = re.search(r'id="card-github".*?</a>', body, re.S)[0]
        self.assertIn("Needs the official Docker image", github)
        self.assertIn("status-light warn", github)

    def test_generic_editor_excludes_github_and_provider_credentials(self):
        account = Config("SponsorsHelper")
        secrets = {
            "github_token": "fixture-github-secret",
            "twocaptcha": "fixture-provider-secret",
            "deathbycaptcha": "fixture-provider-two-secret",
        }
        for key, value in secrets.items():
            account.save(key, value)
        headers, page = self.call("/sources/custom")
        self.assertEqual(200, headers["status"])
        for key, value in secrets.items():
            self.assertNotIn(key, page)
            self.assertNotIn(value, page)

    def test_every_section_page_keeps_its_controls_and_leads_back_to_the_board(self):
        for slug, control in CONTROLS.items():
            with self.subTest(slug=slug):
                headers, body = self.call(f"/settings/{slug}")
                self.assertEqual(200, headers["status"])
                self.assertIn(f'id="{control}"', body)
                self.assertIn('<a href="/settings" class="crumb-up">', body)
                self.assertIn(f'data-slug="{slug}"', body)
                self.assertIn('id="page-status"', body)
                self.assertNotIn('id="settings-menu"', body)
                self.assertNotIn("<details", body)
                self.assertIn("/static/settings.js?v=", body)

    def test_downloader_settings_offer_all_three_backends(self):
        headers, body = self.call("/settings/downloader")
        self.assertEqual(200, headers["status"])
        self.assertIn('class="page-title" data-ui>Downloader</h2>', body)
        self.assertIn('id="select-jdownloader"', body)
        self.assertNotIn("In use", body)
        for name in ("haul", "pyload"):
            self.assertIn(f'href="/settings/downloader?client={name}"', body)
            _, page = self.call(f"/settings/downloader?client={name}")
            self.assertIn(f'id="select-{name}"', page)
            self.assertNotIn('id="jd-form"', page)
        Config("Downloader").save("backend", "haul")
        for query in ("", "?client=unknown"):
            _, body = self.call("/settings/downloader" + query)
            # the one in use is open and marked, and needs no button to choose it
            self.assertIn('id="haul-form"', body)
            self.assertNotIn('id="select-haul"', body)
            self.assertEqual(1, body.count("In use"))

    def test_saved_jdownloader_link_opens_its_form_without_switching_clients(self):
        for selected in ("haul", "pyload"):
            with self.subTest(selected=selected):
                Config("Downloader").save("backend", selected)
                headers, _ = self.call("/settings/jdownloader")
                self.assertIn(headers["status"], (302, 303))
                target = "/settings/downloader?client=jdownloader"
                self.assertTrue(headers["Location"].endswith(target))
                _, page = self.call(target)
                self.assertIn('id="jd-form"', page)
                self.assertEqual(selected, Config("Downloader").get("backend"))

    def test_the_pyload_form_always_links_to_its_script(self):
        for selected in (None, "jdownloader", "pyload"):
            with self.subTest(selected=selected):
                if selected:
                    Config("Downloader").save("backend", selected)
                _, body = self.call("/settings/downloader?client=pyload")
                self.assertEqual(1, body.count('href="/help#pyload-delete-script"'))
                form = re.search(r'<form[^>]*id="pyload-form".*?</form>', body, re.S)[0]
                self.assertIn('href="/help#pyload-delete-script" target="_blank"', form)

    def test_preferences_have_no_light_and_channels_show_on_or_off(self):
        _, board = self.call("/settings")
        for slug in ("crypters", "timeouts"):
            row = re.search(rf'id="card-{slug}".*?</a>', board, re.S)[0]
            self.assertNotIn("status-light", row)
        _, page = self.call("/settings/notifications")
        for provider in ("discord", "telegram", "pushover"):
            row = re.search(rf'id="channel-{provider}".*?</button>', page, re.S)[0]
            self.assertIn('class="status-light none"', row)
        _, crypters = self.call("/settings/crypters")
        self.assertNotIn("status-light", crypters.split('id="page-status"', 1)[1][:200])

    def test_credentials_sit_in_forms_with_their_own_connect_or_test_row(self):
        for slug, form, button in (
            ("downloader", "jd-form", "verifyJDCredentials"),
            ("radarr", "radarr-form", "radarrSaveBtn"),
            ("sonarr", "sonarr-form", "sonarrSaveBtn"),
        ):
            with self.subTest(slug=slug):
                _, body = self.call(f"/settings/{slug}")
                inside = re.search(rf'<form id="{form}".*?</form>', body, re.S)[0]
                self.assertRegex(inside, rf'<button type="submit"[^>]*id="{button}"')
        _, jd = self.call("/settings/downloader")
        self.assertIn('autocomplete="off"', jd)
        self.assertIn('autocomplete="new-password"', jd)
        _, notifications = self.call("/settings/notifications")
        for provider in ("discord", "telegram", "pushover"):
            panel = re.search(
                rf'<form class="row-panel" id="panel-{provider}".*?</form>',
                notifications,
                re.S,
            )[0]
            self.assertRegex(panel, rf'type="submit"[^>]*id="test-{provider}"')

    def test_switches_are_switches_and_silent_is_named_by_its_event(self):
        _, body = self.call("/settings/notifications")
        self.assertNotIn('<input type="checkbox" id=', body)
        silent = re.search(r'<input[^>]*id="(notif-discord-[\w-]+-silent)"[^>]*>', body)
        self.assertIn('role="switch"', silent[0])
        self.assertIn('aria-checked="false"', silent[0])
        base = silent[1][: -len("-silent")]
        # one switch per event; silent delivery is its own group, named by its channel and event
        self.assertIn(
            f'aria-labelledby="silent-title-discord {base}-silent-label"', silent[0]
        )
        self.assertIn(f'id="{base}-label"', body)
        self.assertIn('id="silent-discord"', body)
        self.assertIn("Discord: deliver silently", body)
        self.assertEqual(1, len(re.findall(rf'<input[^>]*id="{base}"', body)))
        # event names are sentence case
        self.assertIn(">Unprotected links<", body)
        self.assertIn(">CAPTCHA required<", body)

    def test_slow_sites_name_the_task_and_the_seconds(self):
        _, body = self.call("/settings/timeouts")
        for task in (
            "Searching",
            "Reading new releases",
            "Opening download links",
            "Signing in",
            "Passing security checks",
        ):
            self.assertIn(f">{task}<", body)
        self.assertIn("15 s → 45 s", body)
        self.assertNotIn("Timeout", body)

    def test_a_new_key_is_shown_once_unmasked_and_the_address_alone_cannot_do_it(self):
        _, masked = self.call("/settings/arr-connection")
        self.assertRegex(masked, r'id="apiKeyInput"[^>]*type="password"')
        # the query string alone never unmasks
        _, replay = self.call("/settings/arr-connection?new-key=1")
        self.assertRegex(replay, r'id="apiKeyInput"[^>]*type="password"')
        # the flag the regeneration sets is used up by the first page that shows the key
        self.values["fresh_api_key"] = True
        _, shown = self.call("/settings/arr-connection")
        self.assertRegex(shown, r'id="apiKeyInput"[^>]*type="text"')
        self.assertIn('data-fresh="true"', shown)
        _, again = self.call("/settings/arr-connection")
        self.assertRegex(again, r'id="apiKeyInput"[^>]*type="password"')
        self.assertNotIn("data-fresh", again)

    def test_disconnect_stays_away_while_sites_need_the_service(self):
        from quasarr.api.config.pages import settings_context
        from quasarr.web.settings import render_settings_page

        ctx = settings_context()
        ctx.update(radarr_ok=True, radarr_url="http://radarr.invalid", sonarr_ok=False)
        ctx["dependents"] = [
            {"key": "AT", "name": "AT", "requires": ["Radarr"]},
            {"key": "BY", "name": "BY", "requires": ["Radarr or Sonarr"]},
            {"key": "CD", "name": "CD", "requires": ["Sonarr"]},
        ]
        body = render_settings_page("radarr", ctx)
        # the row stays, off, with the reason under it; no empty list is left behind
        self.assertRegex(body, r'<button[^>]*id="radarrClearBtn"[^>]*disabled')
        self.assertNotRegex(body, r'id="radarrClearBtn"[^>]* hidden')
        self.assertIn("Remove AT, BY first. They need Radarr.", body)
        self.assertNotIn("CD first", body)
        # with Sonarr set up, BY can use either app
        ctx["sonarr_ok"] = True
        self.assertIn("Remove AT first.", render_settings_page("radarr", ctx))
        ctx["dependents"] = []
        self.assertNotIn("data-locked", render_settings_page("radarr", ctx))

    def test_every_text_that_is_rendered_is_in_each_language(self):
        from bs4 import BeautifulSoup, NavigableString
        from test_settings_i18n import catalogs

        copy = (
            "button,summary,h1,h2,h3,h4,label,p,a,dt,legend,th,option,small,strong,b,"
            ".note,.hint,.status-line,[data-ui]"
        )
        # names, versions and values the page shows as they are
        verbatim = {
            "QuasarrCompanion",
            "Haul",
            "pyLoad",
            "Discord",
            "Telegram",
            "Pushover",
            "E-Mail",
        }
        missing = set()
        for path in ["/settings"] + [f"/settings/{slug}" for slug in SLUGS]:
            _, body = self.call(path)
            soup = BeautifulSoup(body, "html.parser")
            root = soup.select_one("#settings-board, #settings-page")
            for element in root.select(copy):
                if element.find_parent(attrs={"translate": "no"}) or element.get(
                    "data-msg"
                ):
                    continue
                for node in element.children:
                    if not isinstance(node, NavigableString):
                        continue
                    text = " ".join(str(node).split())
                    if not re.search("[A-Za-z]{2}", text) or text in verbatim:
                        continue
                    if element.find_parent(attrs={"data-msg": True}):
                        continue
                    missing.update(
                        (language, text)
                        for language, catalog in catalogs().items()
                        if text not in catalog
                    )
            # a label in a plain span is not translated unless it is marked as interface text
            for element in root.select("span.row-label"):
                text = " ".join(element.get_text().split())
                if (
                    element.has_attr("data-ui")
                    or element.has_attr("data-msg")
                    or element.find(attrs={"data-ui": True})
                    or element.find(class_="setting-row-title")
                    or text in verbatim | {"JDownloader", "Radarr", "Sonarr"}
                ):
                    continue
                missing.add(("unmarked label", text))
            for element in root.select("[data-msg]"):
                key = element["data-msg"]
                missing.update(
                    (language, key)
                    for language, catalog in catalogs().items()
                    if key not in catalog
                )
        self.maxDiff = None
        self.assertEqual([], sorted(missing))

    def test_secrets_are_masked_with_show_and_examples_sit_under_the_field(self):
        for slug, secrets in (
            (
                "notifications",
                (
                    "notification-discord-webhook",
                    "notification-telegram-token",
                    "notification-pushover-token",
                    "notification-pushover-user-key",
                ),
            ),
            ("radarr", ("radarrApiKey",)),
            ("sonarr", ("sonarrApiKey",)),
        ):
            _, body = self.call(f"/settings/{slug}")
            for field in secrets:
                with self.subTest(field=field):
                    self.assertRegex(
                        body,
                        rf'<input id="{field}" type="text" class="mono secret masked"[^>]*autocomplete="off" data-secret',
                    )
                    self.assertIn(f'data-reveal="{field}"', body)
        _, notifications = self.call("/settings/notifications")
        # the chat id is not a secret
        self.assertRegex(
            notifications, r'<input id="notification-telegram-chat-id" type="text"'
        )
        self.assertNotRegex(notifications, r'<input id="notification-[^>]*placeholder=')
        self.assertIn('data-msg="Example: {value}"', notifications)

    def test_connect_reads_test_connection_once_connected(self):
        _, fresh = self.call("/settings/radarr")
        self.assertRegex(fresh, r'id="radarrSaveBtn"[^>]*>Connect<')
        from quasarr.api.config.pages import settings_context
        from quasarr.web.settings import render_settings_page

        ctx = settings_context()
        ctx.update(radarr_ok=True, radarr_url="http://radarr.invalid")
        self.assertRegex(
            render_settings_page("radarr", ctx),
            r'id="radarrSaveBtn"[^>]*>Test connection<',
        )

    def test_the_sites_tile_is_red_only_for_a_broken_site(self):
        from quasarr.web.overview import _sites_status

        self.assertEqual("warn", _sites_status(0, 0, 0)[0])
        self.assertEqual("warn", _sites_status(1, 3, 0)[0])
        self.assertEqual("ok", _sites_status(3, 3, 0)[0])
        self.assertEqual("error", _sites_status(2, 3, 1)[0])

    def test_the_connections_group_says_what_radarr_and_sonarr_are_for(self):
        _, body = self.call("/settings")
        lookup = body.split("Title lookup", 1)[1].split("Downloads", 1)[0]
        self.assertIn(
            "Quasarr asks Radarr and Sonarr for titles when a site needs them.", lookup
        )
        self.assertLess(body.index("Your apps"), body.index("Connections"))
        _, radarr = self.call("/settings/radarr")
        self.assertIn('href="/settings/arr-connection"', radarr)
        self.assertIn("This lets Quasarr look up titles.", radarr)
        self.assertNotIn("movie metadata", radarr)
        # a fresh install has nothing to set up for them: optional, hollow
        for slug in ("radarr", "sonarr"):
            row = re.search(rf'id="card-{slug}".*?</a>', body, re.S)[0]
            self.assertIn("Not needed", row)
            self.assertIn("status-light none", row)
        jd = re.search(r'id="card-downloader".*?</a>', body, re.S)[0]
        self.assertIn("status-light warn", jd)
        self.assertIn("Choose a downloader", jd)

    def test_the_pager_names_both_neighbours_and_stops_at_the_ends(self):
        for index, (slug, _, _) in enumerate(SECTIONS):
            with self.subTest(slug=slug):
                _, body = self.call(f"/settings/{slug}")
                pager = re.search(r'<nav class="pager".*?</nav>', body, re.S)[0]
                previous = re.findall(
                    r'class="pager-prev" rel="prev" href="([^"]+)"', pager
                )
                following = re.findall(
                    r'class="pager-next" rel="next" href="([^"]+)"', pager
                )
                self.assertEqual(
                    [f"/settings/{SLUGS[index - 1]}"] if index else [], previous
                )
                self.assertEqual(
                    [f"/settings/{SLUGS[index + 1]}"] if index < len(SLUGS) - 1 else [],
                    following,
                )
                self.assertIn(
                    f'data-values="{{&quot;position&quot;: {index + 1}, &quot;total&quot;: {len(SLUGS)}}}"',
                    pager,
                )
                self.assertIn(f">{index + 1} of {len(SLUGS)}<", pager)

    def test_pages_apply_instantly_and_offer_no_save_buttons(self):
        for slug in SLUGS:
            with self.subTest(slug=slug):
                _, body = self.call(f"/settings/{slug}")
                labels = re.findall(r"<button[^>]*>([^<]*)</button>", body)
                self.assertEqual([], [t for t in labels if t.startswith("Save")])
                self.assertNotIn('class="section-list"', body)

    def test_the_overview_groups_the_sections(self):
        _, body = self.call("/settings")
        titles = re.findall(r'<h3 class="group-title"[^>]*>([^<]+)</h3>', body)
        self.assertEqual(
            ["Your apps", "Connections", "Title lookup", "Downloads"],
            titles,
        )
        # the last group has one row and no header
        self.assertIn('id="card-notifications"', body)
        self.assertIn("Link protection services", body)
        self.assertIn("Wait times", body)
        self.assertNotIn("Slow sites", body)
        # the row that has no state has no light
        arr = re.search(r'id="card-arr-connection".*?</a>', body, re.S)[0]
        self.assertNotIn("status-light", arr)
        self.assertIn(
            "status-light", re.search(r'id="card-downloader".*?</a>', body, re.S)[0]
        )

    def test_unknown_sections_return_to_the_board(self):
        headers, _ = self.call("/settings/nothing")
        self.assertEqual(302, headers["status"])
        self.assertTrue(headers["Location"].endswith("/settings"))

    def test_the_navigation_marks_settings_on_the_board_and_on_a_page(self):
        for path in ("/settings", "/settings/downloader"):
            with self.subTest(path=path):
                _, body = self.call(path)
                current = re.findall(r'<a href="([^"]+)" aria-current="page"', body)
                self.assertEqual(["/settings"], current)
        _, body = self.call("/")
        self.assertEqual(
            ["/"], re.findall(r'<a href="([^"]+)" aria-current="page"', body)
        )
        self.assertIn('<a href="/settings">', body)

    def test_the_navigation_offers_help(self):
        _, body = self.call("/")
        self.assertIn('<a href="/help">', body)
        self.assertNotIn('<a href="/help" aria-current="page">', body)
        _, body = self.call("/help")
        self.assertIn('<a href="/help" aria-current="page">', body)

    def test_the_overview_puts_pages_without_a_status_under_the_tiles(self):
        _, body = self.call("/")
        main = body.split("<main", 1)[1].split("</main>", 1)[0]
        for slug in ("statistics", "categories", "settings"):
            self.assertNotIn(f'id="tile-{slug}"', main)
        tiles = main.split('id="tiles"', 1)[1]
        after_tiles = tiles.split('class="group-list"', 1)[1]
        for row, href in (
            ("row-statistics", "/statistics"),
            ("row-categories", "/categories"),
            ("row-settings", "/settings"),
            ("help-row", "/help"),
        ):
            self.assertRegex(after_tiles, rf'<a class="row" id="{row}" href="{href}"')

    def test_the_overview_is_a_dashboard_without_settings_forms(self):
        self.values["started_at"] = 1_700_000_000
        self.values["last_checked_version"] = "v.99.0.0"
        headers, body = self.call("/")
        self.assertEqual(200, headers["status"])
        main = body.split("<main", 1)[1].split("</main>", 1)[0]
        self.assertNotIn("<input", main)
        self.assertNotIn("<form", main)
        self.assertNotIn("<details", main)
        # one tile for CAPTCHAs, not a tile and a banner
        self.assertNotIn('id="captcha-action"', main)
        self.assertIn('id="tile-captchas"', main)
        # the sites tile carries the problem; no second banner for it
        self.assertNotIn('id="site-requirements"', main)
        self.assertNotIn('id="sites-needs"', main)
        for tile, href in (
            ("downloader", "/settings/downloader"),
            ("github", "/settings/github"),
            ("sites", "/sites"),
            ("captchas", "/captcha"),
            ("packages", "/packages"),
            ("radarr", "/settings/radarr"),
            ("sonarr", "/settings/sonarr"),
        ):
            self.assertRegex(main, rf'<a class="tile" id="tile-{tile}" href="{href}"')
        self.assertIn('id="tile-quasarr"', main)
        self.assertIn("Update available: 99.0.0", main.replace("v.99.0.0", "99.0.0"))
        self.assertIn('data-started="2023-11-14T22:13:20+00:00"', main)
        self.assertIn("/static/overview.js?v=", body)

    def test_the_overview_shows_the_current_version_without_a_pending_update(self):
        from quasarr.providers.version import get_version

        self.values["last_checked_version"] = f"v.{get_version()}"
        _, body = self.call("/")
        self.assertIn("Up to date", body)
        self.assertNotIn("Update available", body)
        self.assertNotIn('id="quasarr-uptime"', body)

    def test_status_follows_what_is_saved(self):
        def status():
            headers, body = self.call("/api/settings/status", "synthetic-api-key")
            self.assertEqual(200, headers["status"])
            return json.loads(body)["status"]

        before = status()
        self.assertEqual(set(SLUGS) | {"github"}, set(before))
        self.assertEqual(
            ("warn", "Needs the official Docker image"),
            (before["github"]["state"], before["github"]["key"]),
        )
        self.assertEqual(
            ("none", "Not needed"), (before["radarr"]["state"], before["radarr"]["key"])
        )
        self.assertEqual("Off", before["notifications"]["key"])
        self.values["timeout_slow_mode"] = {"search": True, "feed": True}
        self.values["crypters_enabled"] = {next(iter(LINK_PROTECTION_NAMES)): False}
        after = status()
        self.assertEqual(
            {
                "state": None,
                "key": "Longer for {count} steps",
                "values": {"count": 2},
                "page_key": "Longer for {count} steps",
            },
            after["timeouts"],
        )
        # a preference is words and no light
        self.assertIsNone(after["crypters"]["state"])
        self.assertEqual("{count} of {total} used", after["crypters"]["key"])

    def test_the_status_api_needs_the_api_key(self):
        headers, _ = self.call("/api/settings/status")
        self.assertEqual(401, headers["status"])


class SettingsStatusTests(unittest.TestCase):
    def ctx(self, **changes):
        base = {
            "jd_status": {"connected": False, "device_name": ""},
            "jd_user": "",
            "requirements": [],
            "radarr_ok": False,
            "sonarr_ok": False,
            "crypters_enabled": {},
            "notification_settings": {},
            "downloader_status": {"selected": "jdownloader"},
            "timeout_slow_mode_settings": {},
        }
        return settings_status({**base, **changes})

    def test_a_missing_service_is_amber_only_when_a_site_needs_it(self):
        needed = [{"key": "AB", "name": "AB", "missing": ["Radarr or Sonarr"]}]
        for name in ("radarr", "sonarr"):
            self.assertEqual("none", self.ctx()[name]["state"])
            self.assertEqual("warn", self.ctx(requirements=needed)[name]["state"])
            self.assertEqual("ok", self.ctx(**{f"{name}_ok": True})[name]["state"])

    def test_jdownloader_names_its_device_when_connected(self):
        connected = self.ctx(jd_status={"connected": True, "device_name": "box"})
        self.assertEqual(
            {
                "state": "ok",
                "key": "Connected · {device}",
                "values": {"device": "box"},
                "page_key": "JDownloader connected to {device}",
            },
            connected["downloader"],
        )
        self.assertEqual("Not connected", self.ctx(jd_user="me")["downloader"]["key"])
        # never set up is amber and says so; an account that does not connect is red
        self.assertEqual("error", self.ctx(jd_user="me")["downloader"]["state"])
        fresh = self.ctx()["downloader"]
        self.assertEqual(("warn", "Not set up"), (fresh["state"], fresh["key"]))

    def test_an_unused_service_says_so_and_a_needed_one_counts_its_sites(self):
        one = [{"key": "AB", "name": "AB", "missing": ["Radarr"]}]
        two = one + [{"key": "CD", "name": "CD", "missing": ["Radarr"]}]
        entry = self.ctx(requirements=one)["radarr"]
        self.assertEqual(("warn", "Needed by 1 site"), (entry["state"], entry["key"]))
        entry = self.ctx(requirements=two)["radarr"]
        self.assertEqual("Needed by {count} sites", entry["key"])
        self.assertEqual({"count": 2}, entry["values"])
        # one either-or need is said once, as either-or, for both apps
        either = [{"key": "AB", "name": "AB", "missing": ["Radarr or Sonarr"]}]
        for name in ("radarr", "sonarr"):
            entry = self.ctx(requirements=either)[name]
            self.assertEqual(
                ("warn", "Radarr or Sonarr needed"), (entry["state"], entry["key"])
            )

    def test_notifications_name_the_providers_that_are_complete(self):
        incomplete = {
            "telegram_bot_token": "t",
            "pushover_api_token": "p",
            "pushover_user_key": "u",
        }
        entry = self.ctx(notification_settings={"discord_webhook": "w", **incomplete})[
            "notifications"
        ]
        self.assertEqual({"providers": "Discord, Pushover"}, entry["values"])

    def test_crypters_count_the_switches_that_are_on(self):
        off = next(iter(LINK_PROTECTION_NAMES))
        entry = self.ctx(crypters_enabled={off: False})["crypters"]
        total = len(LINK_PROTECTION_NAMES)
        self.assertEqual({"count": total - 1, "total": total}, entry["values"])
        self.assertIsNone(self.ctx()["crypters"]["state"])


if __name__ == "__main__":
    unittest.main()
