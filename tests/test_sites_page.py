# -*- coding: utf-8 -*-

import time
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from bottle import Bottle
from urllib3.exceptions import MaxRetryError, NameResolutionError

from quasarr.providers import auth
from quasarr.providers.utils import extract_kv_pairs
from quasarr.search.sources.helpers.custom_source import FetchResult
from quasarr.storage.setup import sites


class _Config:
    store = {}

    def __init__(self, section):
        self.section = section

    def get(self, key):
        return self.store.get((self.section, key))

    def save(self, key, value):
        self.store[(self.section, key)] = value


def _template():
    return SimpleNamespace(
        language="de",
        supported_categories=[2000],
        requires_login=False,
        requires_account=False,
        invite_only=False,
        requires_browser_solver=False,
    )


class SiteRequirementsTests(unittest.TestCase):
    def test_navigation_counts_sites_once_and_exposes_only_the_count(self):
        app = Bottle()
        sites.setup_site_routes(app, None)
        listing = next(
            route.callback for route in app.routes if route.rule == "/api/sites"
        )
        overview = {
            "sites": [
                {"state": "warn", "missing": ["Login", "Radarr"]},
                {"state": "error", "missing": []},
                {"state": "warn", "missing": []},
                {"state": "ok", "missing": []},
            ],
            "catalog": [],
        }
        with (
            patch.object(sites, "sites_overview", return_value=overview),
            patch.object(sites, "request") as request,
            patch.object(sites, "response"),
        ):
            request.query = {"view": "issues"}
            self.assertEqual(listing(), {"success": True, "issue_count": 2})
            request.query = {}
            self.assertEqual(listing(), {"success": True, "issue_count": 2, **overview})

    def overview(self, radarr=False, sonarr=False, onboarding=False):
        source = _template()
        source.requires_login = True
        _Config.store = {("Hostnames", "ab"): "ab.invalid", ("AB", "user"): "example"}
        with (
            patch.object(sites, "Config", _Config),
            patch.object(sites, "DataBase") as db,
            patch.object(sites, "get_all_hostname_issues", return_value={}),
            patch(
                "quasarr.search.sources.templates.get_templates",
                return_value={"ab": source},
            ),
            patch("quasarr.search.sources.templates.is_modified", return_value=False),
            patch(
                "quasarr.search.sources.helpers.get_radarr_required_hostnames",
                return_value=["ab", "c1"],
            ),
            patch(
                "quasarr.search.sources.helpers.get_sonarr_required_hostnames",
                return_value=["ab"],
            ),
            patch(
                "quasarr.storage.setup.radarr.is_radarr_configured", return_value=radarr
            ),
            patch(
                "quasarr.storage.setup.sonarr.is_sonarr_configured", return_value=sonarr
            ),
            patch(
                "quasarr.storage.custom_sources.load_definitions",
                return_value={"c1": {"enabled": True}, "c2": {"enabled": False}},
            ),
            patch(
                "quasarr.search.sources.helpers.custom_source.CustomSource",
                return_value=source,
            ),
        ):
            db.return_value.retrieve.return_value = None
            return sites.sites_overview(None, onboarding)["sites"]

    def test_all_requirements_survive_login_and_custom_site_checks(self):
        for onboarding in (False, True):
            builtin, custom, disabled = self.overview(onboarding=onboarding)
            self.assertEqual(builtin["missing"], ["Radarr or Sonarr", "Login"])
            self.assertEqual(custom["missing"], ["Radarr"])
            self.assertNotIn("Browser", builtin["requires"])
            self.assertNotIn("Browser", custom["requires"])
            self.assertEqual(disabled["missing"], [])
            self.assertEqual(builtin["state"], "warn")
            self.assertEqual(custom["state"], "warn")
            self.assertNotIn("password", builtin)

    def test_either_metadata_client_satisfies_dual_site_only(self):
        for radarr, sonarr in [(True, False), (False, True)]:
            builtin, custom, _ = self.overview(radarr, sonarr)
            self.assertEqual(builtin["missing"], ["Login"])
            self.assertEqual("Radarr" in custom["missing"], not radarr)


class ImportUrlTests(unittest.TestCase):
    def import_list(self, text):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from quasarr.storage.setup import hostnames

        session = MagicMock()
        fetched = session.__enter__.return_value.get.return_value.__enter__.return_value
        fetched.encoding = "utf-8"
        fetched.iter_content.return_value = [text.encode()]
        with (
            patch.object(
                hostnames,
                "request",
                SimpleNamespace(json={"url": "https://x.invalid/l"}),
            ),
            patch.object(hostnames, "public_http_session", return_value=session),
        ):
            return hostnames.import_hostnames_from_url()

    def test_a_list_with_only_refused_addresses_still_reports_each_one(self):
        data = self.import_list("AT = zz.invalid\nBY = nodot")
        self.assertFalse(data["success"])
        self.assertEqual({"at", "by"}, set(data["errors"]))
        self.assertEqual("zz.invalid", data["errors"]["at"]["hostname"])
        self.assertTrue(data["errors"]["by"]["error"])

    def test_a_mixed_list_keeps_both_halves(self):
        data = self.import_list("AT = at.invalid\nBY = nomatch.invalid")
        self.assertTrue(data["success"])
        self.assertEqual({"at": "at.invalid"}, data["hostnames"])
        self.assertEqual({"by"}, set(data["errors"]))


class ParseHostnameListTests(unittest.TestCase):
    def test_comments_and_section_headers_are_not_addresses(self):
        entries = sites.parse_hostname_list(
            "[Hostnames]\n# comment\n; note\nat = at.invalid\n[broken"
        )
        self.assertEqual([{"hostname": "at.invalid", "key": "at"}], entries[:1])
        self.assertNotIn("hostnames", [e["hostname"] for e in entries])

    def test_a_line_the_url_parser_refuses_is_invalid_not_an_error(self):
        result = sites.check_hostname(None, "[broken.invalid")
        self.assertEqual("Not a valid address", result["blocked"])

    def test_reads_lines_urls_and_community_pairs(self):
        entries = sites.parse_hostname_list(
            "https://www.one.invalid/path\n two.invalid, three.invalid\nab = four.invalid\none.invalid"
        )

        self.assertEqual(
            [
                {"hostname": "one.invalid", "key": None},
                {"hostname": "two.invalid", "key": None},
                {"hostname": "three.invalid", "key": None},
                {"hostname": "four.invalid", "key": "ab"},
            ],
            entries,
        )

    def test_caps_the_number_of_hostnames(self):
        text = "\n".join(f"site{i}.invalid" for i in range(sites.MAX_HOSTNAMES + 5))
        self.assertEqual(sites.MAX_HOSTNAMES, len(sites.parse_hostname_list(text)))


class ListLinkKeyTests(unittest.TestCase):
    def test_list_files_may_write_keys_in_either_case(self):
        self.assertEqual(
            {"ab": "ab.invalid", "xy": "xy.invalid"},
            extract_kv_pairs("AB = ab.invalid\nxy=xy.invalid\nzz = nope", ["ab", "xy"]),
        )


class CheckHostnameTests(unittest.TestCase):
    def setUp(self):
        _Config.store = {}
        templates = {"ab": _template(), "xy": _template()}
        patches = [
            patch.object(sites, "Config", _Config),
            patch(
                "quasarr.search.sources.templates.get_templates",
                return_value=templates,
            ),
            patch("quasarr.storage.custom_sources.load_definitions", return_value={}),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def _check(self, hostname, detected=(), named_key=None):
        fetch = lambda *_args, **_kwargs: FetchResult("<html></html>", None, 200)  # noqa: E731
        with patch(
            "quasarr.search.sources.helpers.custom_suggest.detect_templates",
            return_value=list(detected),
        ):
            return sites.check_hostname(None, hostname, named_key, fetch=fetch)

    def test_blocks_link_protection_services(self):
        result = self._check("filecrypt.invalid")
        self.assertIn("blocked", result)
        self.assertEqual([], result["verified"])

    def test_reports_a_hostname_that_is_already_added(self):
        _Config.store[("Hostnames", "ab")] = "www.ab-site.invalid"
        self.assertEqual("AB", self._check("ab-site.invalid")["added_as"])

    def test_verified_template_comes_first_and_letter_fits_follow(self):
        result = self._check("abxy.invalid", detected=[{"key": "XY", "rows": 12}])

        self.assertEqual(
            [("XY", 12)], [(c["key"], c["rows"]) for c in result["verified"]]
        )
        self.assertEqual(["AB"], [c["key"] for c in result["possible"]])

    def test_unreachable_site_gets_a_short_reason(self):
        unresolved = requests.ConnectionError(
            MaxRetryError(
                None, "/", NameResolutionError("site.invalid", None, OSError())
            )
        )
        fetch = lambda *_args, **_kwargs: FetchResult(  # noqa: E731
            None, f"Request failed: {unresolved}", None, cause=unresolved
        )
        with patch(
            "quasarr.search.sources.helpers.custom_suggest.detect_templates",
            return_value=[],
        ):
            result = sites.check_hostname(None, "site.invalid", fetch=fetch)
        self.assertEqual("the name does not resolve", result["unreachable"])
        self.assertEqual({}, result["unreachable_args"])
        page = FetchResult(None, "x", 503)
        self.assertEqual(
            ("it answered with HTTP {status}", {"status": 503}),
            sites._short_error(page),
        )

    def test_named_key_must_fit_the_hostname(self):
        self.assertEqual("AB", self._check("ab.invalid", named_key="ab")["named"])
        wrong = self._check("ab.invalid", named_key="xy")
        self.assertEqual("{key} does not fit this hostname", wrong["named_error"])
        self.assertEqual({"key": "XY"}, wrong["named_error_args"])


class AddBuiltinSiteTests(unittest.TestCase):
    def setUp(self):
        _Config.store = {}

    def _add(self, key, hostname):
        with (
            patch.object(sites, "Config", _Config),
            patch(
                "quasarr.search.sources.templates.get_templates",
                return_value={"ab": _template()},
            ),
            patch.object(sites, "clear_hostname_issue"),
            patch.object(sites, "refresh_configured_hostnames"),
        ):
            return sites.add_builtin_site(key, hostname)

    def test_saves_a_fitting_hostname(self):
        self.assertIsNone(self._add("AB", "https://ab.invalid/"))
        self.assertEqual("ab.invalid", _Config.store[("Hostnames", "ab")])

    def test_refuses_a_hostname_outside_the_letter_rule(self):
        self.assertIn("does not contain", self._add("ab", "other.invalid"))
        self.assertNotIn(("Hostnames", "ab"), _Config.store)

    def test_refuses_an_unknown_site(self):
        self.assertEqual("Unknown built-in site", self._add("zz", "zz.invalid"))


class _SiteTestCase(unittest.TestCase):
    """Three built-in sites, one custom site and an isolated address store."""

    def setUp(self):
        _Config.store = {
            ("Hostnames", "ab"): "ab.invalid",
            ("Hostnames", "xy"): "old-xy.invalid",
        }
        templates = {"ab": _template(), "xy": _template(), "cd": _template()}
        custom = {"c1": {"key": "c1", "name": "Mine", "hostname": "mine.invalid"}}
        patches = [
            patch.object(sites, "Config", _Config),
            patch.object(sites, "clear_hostname_issue"),
            patch.object(sites, "refresh_configured_hostnames"),
            patch(
                "quasarr.search.sources.templates.get_templates",
                return_value=templates,
            ),
            patch(
                "quasarr.storage.custom_sources.load_definitions",
                return_value=custom,
            ),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)


class PlanImportTests(_SiteTestCase):
    def plan(self, text):
        # every path check_hostname uses would raise: planning must reach none of them
        boom = Mock(side_effect=AssertionError("planning touched the network"))
        with (
            patch("quasarr.search.sources.helpers.custom_source.fetch_markup", boom),
            patch(
                "quasarr.search.sources.helpers.custom_suggest.detect_templates", boom
            ),
            patch(
                "quasarr.search.sources.helpers.custom_suggest.trial_feed_rows", boom
            ),
            patch.object(sites, "check_hostname", boom),
        ):
            lines = sites.plan_import(text)
        boom.assert_not_called()
        return {line["hostname"]: line for line in lines}

    def test_named_lines_are_sorted_without_any_network_call(self):
        lines = self.plan(
            "ab = ab.invalid\n"
            "xy = new-xy.invalid\n"
            "cd = cd-site.invalid\n"
            "ab = other.invalid\n"
            "zz = zz.invalid\n"
            "mine.invalid\n"
            "mystery.invalid"
        )
        self.assertEqual("unchanged", lines["ab.invalid"]["kind"])
        self.assertEqual("moved", lines["new-xy.invalid"]["kind"])
        self.assertEqual("old-xy.invalid", lines["new-xy.invalid"]["previous"])
        self.assertEqual("new", lines["cd-site.invalid"]["kind"])
        self.assertEqual("CD", lines["cd-site.invalid"]["key"])
        self.assertEqual("invalid", lines["other.invalid"]["kind"])
        self.assertIn("does not contain", lines["other.invalid"]["error"])
        self.assertIn(
            "does not contain", self.plan("cd = nope.invalid")["nope.invalid"]["error"]
        )
        self.assertEqual("invalid", lines["zz.invalid"]["kind"])
        self.assertEqual("unchanged", lines["mine.invalid"]["kind"])
        self.assertEqual("C1", lines["mine.invalid"]["key"])
        self.assertEqual("check", lines["mystery.invalid"]["kind"])
        self.assertIsNone(lines["mystery.invalid"]["key"])

    def test_lines_left_out_are_listed_with_their_reason(self):
        unnamed = "\n".join(f"site{i}.invalid" for i in range(sites.MAX_HOSTNAMES + 2))
        lines = sites.plan_import(unnamed + "\nsite0.invalid")
        left = [line for line in lines if line["kind"] == "invalid"]
        self.assertEqual(
            [
                ("site40.invalid", "Over the limit of {max} lines"),
                ("site41.invalid", "Over the limit of {max} lines"),
                ("site0.invalid", "Listed twice"),
            ],
            [(line["hostname"], line["error"]) for line in left],
        )
        self.assertEqual({"max": sites.MAX_HOSTNAMES}, left[0]["error_args"])
        self.assertEqual(len(lines), sites.MAX_HOSTNAMES + 3)
        # the lines that are kept are unchanged
        self.assertEqual(
            sites.MAX_HOSTNAMES,
            len(sites.parse_hostname_list(unnamed + "\nsite0.invalid")),
        )

    def test_a_config_style_list_plans_only_its_addresses(self):
        lines = sites.plan_import("[Hostnames]\n# comment\nab = ab.invalid")
        self.assertEqual(["ab.invalid"], [line["hostname"] for line in lines])

    def test_a_key_without_an_address_is_one_invalid_line(self):
        lines = sites.plan_import("AB = \ncd = cd-site.invalid")
        self.assertEqual(2, len(lines))
        self.assertEqual("", lines[0]["hostname"])
        self.assertEqual("AB", lines[0]["key"])
        self.assertEqual("invalid", lines[0]["kind"])
        self.assertEqual("No address after {key} =", lines[0]["error"])
        self.assertEqual({"key": "AB"}, lines[0]["error_args"])
        self.assertEqual(1, len(sites.plan_import("ab =")))

    def test_errors_are_catalog_keys_with_their_values(self):
        lines = self.plan("zz = zz.invalid\ncd = nope.invalid\ncd = nodot")
        self.assertEqual("{key} is not a known site", lines["zz.invalid"]["error"])
        self.assertEqual({"key": "ZZ"}, lines["zz.invalid"]["error_args"])
        self.assertEqual(
            {"domain": "nope.invalid", "shorthand": "cd"},
            lines["nope.invalid"]["error_args"],
        )
        self.assertIn("{domain}", lines["nodot"]["error"])
        self.assertNotIn("Error:", lines["nodot"]["error"])

    def test_a_key_listed_twice_is_invalid_the_second_time(self):
        lines = self.plan("cd = cd-site.invalid\ncd = cd-two.invalid")
        self.assertEqual("new", lines["cd-site.invalid"]["kind"])
        self.assertEqual("Listed twice", lines["cd-two.invalid"]["error"])

    def test_a_line_another_site_already_holds_does_not_reserve_its_key(self):
        lines = self.plan("cd = ab.invalid\ncd = cd-site.invalid")
        self.assertEqual("AB", lines["ab.invalid"]["key"])
        self.assertEqual("new", lines["cd-site.invalid"]["kind"])

    def test_named_lines_are_capped_far_above_unnamed_ones(self):
        named = "\n".join(f"cd = cd{i}.invalid" for i in range(60))
        unnamed = "\n".join(f"site{i}.invalid" for i in range(60))
        entries = sites.parse_hostname_list(named + "\n" + unnamed)
        self.assertEqual(60, sum(bool(entry["key"]) for entry in entries))
        self.assertEqual(
            sites.MAX_HOSTNAMES, sum(not entry["key"] for entry in entries)
        )
        many = "\n".join(f"cd = cd{i}.invalid" for i in range(400))
        self.assertEqual(
            sites.MAX_NAMED_HOSTNAMES, len(sites.parse_hostname_list(many))
        )

    def test_the_network_check_stays_capped(self):
        text = "\n".join(f"site{i}.invalid" for i in range(sites.MAX_HOSTNAMES + 5))
        with patch.object(sites, "check_hostname", return_value={}) as check:
            sites.check_hostnames(None, text)
        self.assertEqual(sites.MAX_HOSTNAMES, check.call_count)


class ApplySitesTests(_SiteTestCase):
    def test_a_multi_site_apply_and_its_undo_record_the_sites_once_each(self):
        sites.refresh_configured_hostnames.reset_mock()
        applied, _ = sites.apply_sites(
            [
                {"key": "XY", "hostname": "new-xy.invalid"},
                {"key": "CD", "hostname": "cd-site.invalid"},
            ]
        )
        self.assertEqual(2, len(applied))
        self.assertEqual(1, sites.refresh_configured_hostnames.call_count)
        sites.refresh_configured_hostnames.reset_mock()
        sites.apply_sites(
            [{"key": e["key"], "hostname": e["previous"]} for e in applied]
        )
        self.assertEqual(1, sites.refresh_configured_hostnames.call_count)
        sites.refresh_configured_hostnames.reset_mock()
        sites.apply_sites([{"key": "ZZ", "hostname": "zz.invalid"}])
        sites.refresh_configured_hostnames.assert_not_called()

    def test_a_key_listed_twice_undoes_to_its_first_previous_address(self):
        entries = [
            {"key": "XY", "hostname": "first-xy.invalid"},
            {"key": "XY", "hostname": "second-xy.invalid"},
        ]
        applied, failed = sites.apply_sites(entries)
        self.assertEqual([], failed)
        self.assertEqual(["old-xy.invalid"] * 2, [e["previous"] for e in applied])
        sites.apply_sites(
            [{"key": e["key"], "hostname": e["previous"]} for e in reversed(applied)]
        )
        self.assertEqual("old-xy.invalid", _Config.store[("Hostnames", "xy")])

    def test_entries_that_are_not_objects_fail_without_stopping_the_rest(self):
        applied, failed = sites.apply_sites(
            ["xy", None, {"key": "CD", "hostname": "cd-site.invalid"}]
        )
        self.assertEqual(["CD"], [e["key"] for e in applied])
        self.assertEqual(["Invalid entry"] * 2, [e["error"] for e in failed])

    def test_a_restore_keeps_the_previous_address_exactly(self):
        _Config.store[("Hostnames", "xy")] = "www.old-xy.invalid"
        applied, _ = sites.apply_sites([{"key": "XY", "hostname": "new-xy.invalid"}])
        self.assertEqual("www.old-xy.invalid", applied[0]["previous"])
        sites.apply_sites(
            [{"key": "XY", "hostname": applied[0]["previous"], "restore": True}]
        )
        self.assertEqual("www.old-xy.invalid", _Config.store[("Hostnames", "xy")])
        # an address that no longer fits the key takes the normal, checked path
        _, failed = sites.apply_sites(
            [{"key": "XY", "hostname": "nothing.invalid", "restore": True}]
        )
        self.assertEqual(1, len(failed))

    def test_a_restore_takes_only_the_value_that_was_just_replaced(self):
        _Config.store[("Hostnames", "xy")] = "www.Old-xy.invalid"
        sites.apply_sites([{"key": "XY", "hostname": "new-xy.invalid"}])
        # an address nobody replaced is checked and normalised like any other
        sites.apply_sites(
            [{"key": "XY", "hostname": "WWW.Other-xy.invalid", "restore": True}]
        )
        self.assertNotEqual("WWW.Other-xy.invalid", _Config.store[("Hostnames", "xy")])
        sites.apply_sites(
            [{"key": "XY", "hostname": "www.Old-xy.invalid", "restore": True}]
        )
        self.assertEqual("www.Old-xy.invalid", _Config.store[("Hostnames", "xy")])

    def test_a_removal_keeps_the_issue_and_its_undo_restores_the_exact_address(self):
        _Config.store[("Hostnames", "xy")] = "www.old-xy.invalid"
        sites.clear_hostname_issue.reset_mock()
        self.assertTrue(sites.remove_site("xy"))
        sites.clear_hostname_issue.assert_not_called()
        _, failed = sites.apply_sites(
            [{"key": "XY", "hostname": "www.old-xy.invalid", "restore": True}]
        )
        self.assertEqual([], failed)
        sites.clear_hostname_issue.assert_not_called()
        self.assertEqual("www.old-xy.invalid", _Config.store[("Hostnames", "xy")])

    def test_removing_a_built_in_site_clears_its_address(self):
        self.assertTrue(sites.remove_site("xy"))
        self.assertEqual("", _Config.store[("Hostnames", "xy")])
        with (
            patch(
                "quasarr.storage.custom_sources.delete_definition", return_value=True
            ) as delete,
            patch.object(sites, "refresh_configured_hostnames") as refresh,
        ):
            self.assertTrue(sites.remove_site("c1"))
        delete.assert_called_once_with("c1")
        # the removed site is no longer among today's configured ones
        refresh.assert_called_once_with()

    def test_reports_what_each_address_was_before_so_it_can_be_undone(self):
        applied, failed = sites.apply_sites(
            [
                {"key": "XY", "hostname": "new-xy.invalid"},
                {"key": "CD", "hostname": "cd-site.invalid"},
                {"key": "ZZ", "hostname": "zz.invalid"},
                {"key": "AB", "hostname": "other.invalid"},
            ]
        )
        self.assertEqual(
            [
                {
                    "key": "XY",
                    "hostname": "new-xy.invalid",
                    "previous": "old-xy.invalid",
                },
                {"key": "CD", "hostname": "cd-site.invalid", "previous": ""},
            ],
            applied,
        )
        self.assertEqual(["ZZ", "AB"], [entry["key"] for entry in failed])
        self.assertEqual("new-xy.invalid", _Config.store[("Hostnames", "xy")])
        self.assertEqual("ab.invalid", _Config.store[("Hostnames", "ab")])

        sites.apply_sites(
            [{"key": entry["key"], "hostname": entry["previous"]} for entry in applied]
        )
        self.assertEqual("old-xy.invalid", _Config.store[("Hostnames", "xy")])
        self.assertEqual("", _Config.store[("Hostnames", "cd")])


class VerifySiteTests(_SiteTestCase):
    def verify(
        self,
        rows=None,
        key="ab",
        seconds=None,
        delay=0,
        overrides=None,
        builds=True,
        definitions=None,
    ):
        def trial(*_args):
            time.sleep(delay)
            return rows

        with (
            patch(
                "quasarr.search.sources.helpers.custom_suggest.trial_feed_rows",
                side_effect=trial,
            ) as trial_feed_rows,
            patch(
                "quasarr.storage.template_overrides.load_overrides",
                return_value=overrides or {},
            ),
            patch(
                "quasarr.search.sources.templates.build_template",
                side_effect=None if builds else ValueError("stale"),
            ),
            patch(
                "quasarr.storage.custom_sources.load_definitions",
                return_value=definitions or {},
            ),
            patch(
                "quasarr.search.sources.helpers.custom_suggest.trial_custom_rows",
                return_value=rows,
            ) as trial_custom_rows,
        ):
            self.custom_trial = trial_custom_rows
            if seconds is None:
                result = sites.verify_site(None, key)
            else:
                with patch(
                    "quasarr.search.sources.helpers.custom_suggest.TRIAL_SECONDS",
                    seconds,
                ):
                    result = sites.verify_site(None, key)
        return result, trial_feed_rows

    def test_reports_the_releases_found_on_the_saved_address(self):
        result, trial = self.verify(rows=7)
        self.assertEqual({"success": True, "ok": True, "rows": 7}, result)
        trial.assert_called_once_with(None, "ab", "ab.invalid", None)
        self.assertEqual("ab.invalid", _Config.store[("Hostnames", "ab")])

    def test_a_custom_site_is_tested_on_its_own_definition(self):
        definition = {"key": "c1", "name": "Mine", "enabled": True}
        result, trial = self.verify(rows=5, key="c1", definitions={"c1": definition})
        self.assertEqual({"success": True, "ok": True, "rows": 5}, result)
        self.custom_trial.assert_called_once_with(None, definition)
        trial.assert_not_called()
        off = {"key": "c1", "name": "Mine", "enabled": False}
        result, _ = self.verify(rows=5, key="c1", definitions={"c1": off})
        self.assertFalse(result["ok"])

    def test_the_saved_reader_override_is_used(self):
        changes = {"hooks": {"feed": "custom_feed"}}
        _, trial = self.verify(rows=2, overrides={"ab": changes})
        trial.assert_called_once_with(None, "ab", "ab.invalid", changes)

    def test_changes_that_no_longer_build_fall_back_to_the_shipped_reader(self):
        result, trial = self.verify(
            rows=2, overrides={"ab": {"urls": {}}}, builds=False
        )
        self.assertEqual({"success": True, "ok": True, "rows": 2}, result)
        trial.assert_called_once_with(None, "ab", "ab.invalid", None)

    def test_a_working_reader_clears_the_recorded_issue(self):
        self.verify(rows=7)
        sites.clear_hostname_issue.assert_called_once_with("ab")
        sites.clear_hostname_issue.reset_mock()
        self.verify(rows=0)
        sites.clear_hostname_issue.assert_not_called()

    def test_finding_nothing_is_not_ok(self):
        result, _ = self.verify(rows=0)
        self.assertFalse(result["ok"])

    def test_a_slow_site_does_not_hold_the_answer(self):
        started = time.monotonic()
        result, _ = self.verify(rows=3, seconds=0.05, delay=0.6)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(
            {"success": True, "ok": False, "error": "did not answer in time"}, result
        )

    def test_unknown_and_unset_sites(self):
        self.assertIsNone(self.verify(key="zz")[0])
        result, trial = self.verify(key="cd")
        self.assertFalse(result["ok"])
        trial.assert_not_called()


class SiteDetailTests(_SiteTestCase):
    OVERVIEW = {
        "sites": [
            {
                "key": "AB",
                "kind": "builtin",
                "hostname": "ab.invalid",
                "missing": [],
                "days": [{"day": "2026-12-01", "state": "ok"}],
            },
            {"key": "C1", "kind": "custom", "hostname": "mine.invalid", "missing": []},
        ],
        "catalog": [{"key": "CD", "added": False}],
    }

    def detail(self, key):
        issues = {"ab": {"operation": "search", "error": "login required"}}
        with (
            patch.object(sites, "sites_overview", return_value=self.OVERVIEW),
            patch.object(sites, "get_all_hostname_issues", return_value=issues),
        ):
            return sites.site_detail(None, key)

    def test_the_issue_time_carries_an_offset(self):
        issues = {"ab": {"operation": "feed", "timestamp": "2026-12-01T10:00:00"}}
        with (
            patch.object(sites, "sites_overview", return_value=self.OVERVIEW),
            patch.object(sites, "get_all_hostname_issues", return_value=issues),
        ):
            stamp = sites.site_detail(None, "ab")["issue"]["timestamp"]
        self.assertIsNotNone(datetime.fromisoformat(stamp).utcoffset())

    def test_the_site_entry_carries_its_days_issue_and_editor(self):
        detail = self.detail("ab")
        self.assertEqual([{"day": "2026-12-01", "state": "ok"}], detail["days"])
        self.assertEqual("login required", detail["issue"]["error"])
        self.assertEqual("/sites/edit/ab", detail["edit_url"])
        self.assertTrue(detail["configured"])

    def test_custom_sites_link_to_their_own_editor(self):
        detail = self.detail("c1")
        self.assertEqual("/sources/custom/c1", detail["edit_url"])
        self.assertIsNone(detail["issue"])

    def test_supported_sites_not_added_and_unknown_sites(self):
        self.assertEqual(
            {
                "configured": False,
                "key": "CD",
                "added": False,
                "edit_url": "/sites/edit/cd",
            },
            self.detail("cd"),
        )
        self.assertIsNone(self.detail("zz"))


def wsgi_get(app, path, query=""):
    """One GET through the Bottle app; the JSON body, or the headers of a redirect."""
    import io
    import json

    captured = {}

    def start_response(status, headers, exc_info=None):
        captured["status"] = status

    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "SERVER_NAME": "x.invalid",
        "SERVER_PORT": "80",
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(),
    }
    return json.loads(b"".join(app(environ, start_response)))


class DaysTests(unittest.TestCase):
    HISTORY = {
        "days": [f"2026-12-{day:02d}" for day in range(1, 10)],
        "hosts": [None, None, 3, 3, 3, 3, 3, 3, 3],
        "configured": [None, None] + [["AB", "CD", "C1"]] * 7,
        "issue_hosts": [[], [], [], [], [], ["AB"], [], [], ["CD"]],
        "timeout_hosts": [[], [], [], [], [], [], ["AB"], [], []],
    }

    def test_a_site_added_today_has_no_good_days_before_it(self):
        history = {**self.HISTORY, "configured": [None] * 8 + [["AB"]]}
        self.assertEqual(
            [None, None, None, "error", "timeout", None, "ok"],
            [day["state"] for day in sites._days_for(history, "ab")],
        )

    def test_days_without_recorded_sites_are_unknown(self):
        history = {k: v for k, v in self.HISTORY.items() if k != "configured"}
        self.assertEqual(
            {"error", "timeout", None},
            {d["state"] for d in sites._days_for(history, "ab")},
        )

    def test_the_last_seven_days_map_to_one_sites_results(self):
        days = sites._days_for(self.HISTORY, "ab")
        self.assertEqual("2026-12-03", days[0]["day"])
        self.assertEqual(
            ["ok", "ok", "ok", "error", "timeout", "ok", "ok"],
            [day["state"] for day in days],
        )
        self.assertEqual(
            {None},
            {
                d["state"]
                for d in sites._days_for(
                    {
                        **self.HISTORY,
                        "hosts": [None] * 9,
                        "issue_hosts": [[]] * 9,
                        "timeout_hosts": [[]] * 9,
                    },
                    "ab",
                )
            },
        )
        self.assertEqual([], sites._days_for(None, "ab"))
        self.assertEqual([], sites._days_for({"days": [1]}, "ab"))

    def overview(self, route=None, ready=True, needy=(), definitions=None, **kwargs):
        _Config.store = {
            ("Hostnames", "ab"): "ab.invalid",
            ("Hostnames", "cd"): "cd.invalid",
        }
        templates = {"ab": _template(), "cd": _template()}
        for key in needy:
            templates[key].requires_login = True
        stats = Mock()
        stats.return_value.get_history.return_value = self.HISTORY
        with (
            patch.object(sites, "Config", _Config),
            patch.object(sites, "DataBase"),
            patch.object(sites, "get_all_hostname_issues", return_value={}),
            patch("quasarr.providers.statistics.StatsHelper", stats),
            patch(
                "quasarr.search.sources.templates.get_templates", return_value=templates
            ),
            patch("quasarr.search.sources.templates.is_modified", return_value=False),
            patch(
                "quasarr.search.sources.helpers.get_radarr_required_hostnames",
                return_value=[],
            ),
            patch(
                "quasarr.search.sources.helpers.get_sonarr_required_hostnames",
                return_value=[],
            ),
            patch(
                "quasarr.storage.setup.radarr.is_radarr_configured", return_value=True
            ),
            patch(
                "quasarr.storage.setup.sonarr.is_sonarr_configured", return_value=True
            ),
            patch(
                "quasarr.storage.custom_sources.load_definitions",
                return_value=definitions or {},
            ),
        ):
            if route is None:
                result = sites.sites_overview(None, **kwargs)["sites"]
            else:
                app = Bottle()
                sites.setup_site_routes(app, None)
                result = wsgi_get(app, "/api/sites", route)
        return result, stats

    def test_the_overview_skips_the_history_unless_days_are_asked_for(self):
        result, stats = self.overview()
        stats.return_value.get_history.assert_not_called()
        self.assertEqual([], result[0]["days"])

    def test_the_issues_and_list_views_never_read_the_history(self):
        for query in ("view=issues", "view=list"):
            _, stats = self.overview(route=query)
            stats.return_value.get_history.assert_not_called()

    def test_only_the_full_view_reads_the_history(self):
        result, stats = self.overview(route="")
        stats.return_value.get_history.assert_called_once_with(record=False)
        self.assertEqual(7, len(result["sites"][0]["days"]))
        self.assertIn("catalog", result)

    def test_the_list_view_has_sites_but_no_catalog(self):
        result, _ = self.overview(route="view=list")
        self.assertEqual(["AB", "CD"], [site["key"] for site in result["sites"]])
        self.assertNotIn("catalog", result)
        self.assertEqual([], result["sites"][0]["days"])
        issues, _ = self.overview(route="view=issues")
        self.assertNotIn("sites", issues)

    def test_the_existence_check_of_a_page_never_reads_the_history(self):
        with (
            patch("quasarr.providers.statistics.StatsHelper.get_history") as history,
            patch("quasarr.storage.custom_sources.load_definitions", return_value={}),
        ):
            self.assertEqual("/sites/edit/at", sites._edit_url("at"))
            self.assertIsNone(sites._edit_url("zz"))
        history.assert_not_called()

    def test_overview_reads_the_history_once_for_every_site(self):
        result, stats = self.overview(include_days=True)
        stats.return_value.get_history.assert_called_once_with(record=False)
        self.assertEqual(7, len(result[0]["days"]))
        self.assertEqual("error", result[0]["days"][3]["state"])
        self.assertEqual("ok", result[1]["days"][3]["state"])

    def test_a_site_that_cannot_search_has_no_ok_days(self):
        result, _ = self.overview(
            ready=False, needy=("ab",), definitions={}, include_days=True
        )
        ab, cd = result
        self.assertEqual(["Login"], ab["missing"])
        self.assertNotIn("ok", {day["state"] for day in ab["days"]})
        self.assertEqual("error", ab["days"][3]["state"])
        self.assertIn("ok", {day["state"] for day in cd["days"]})

    def test_a_switched_off_custom_site_has_no_ok_days(self):
        definition = {"key": "c1", "name": "Mine", "hostname": "m.invalid"}
        result, _ = self.overview(
            definitions={"c1": {**definition, "enabled": False}}, include_days=True
        )
        off = result[-1]
        self.assertEqual("Switched off", off["status"])
        self.assertNotIn("ok", {day["state"] for day in off["days"]})
        on, _ = self.overview(
            definitions={"c1": {**definition, "enabled": True}}, include_days=True
        )
        self.assertIn("ok", {day["state"] for day in on[-1]["days"]})

    def test_a_recorded_failure_is_exposed_as_operation_and_error(self):
        issues = {"ab": {"operation": "feed", "error": "boom"}}
        with patch.object(sites, "get_all_hostname_issues", return_value=issues):
            self.assertEqual(
                {"operation": "feed", "error": "boom"},
                sites._failure("ab", issues, "error"),
            )
        self.assertEqual(
            {"operation": "", "error": ""}, sites._failure("ab", issues, "ok")
        )


class SiteRoutesTests(unittest.TestCase):
    def test_new_api_routes_need_the_api_key(self):
        app = Bottle()
        sites.setup_site_routes(app, None)
        routes = {(route.method, route.rule): route for route in app.routes}
        for method, rule in [
            ("POST", "/api/sites/plan"),
            ("POST", "/api/sites/apply"),
            ("POST", "/api/sites/<key>/verify"),
            ("POST", "/api/sites/<key>/enabled"),
            ("GET", "/api/sites/<key>/detail"),
        ]:
            callback = routes[(method, rule)].callback
            self.assertEqual(
                auth._AUTH_MODE_API_KEY,
                getattr(callback, auth._AUTH_MODE_ATTR, None),
                rule,
            )
        self.assertIn(("GET", "/sites/<key>"), routes)
        self.assertIn(("GET", "/sites/<key>/reader"), routes)


class SwitchSiteTests(unittest.TestCase):
    DEFINITION = {
        "key": "c1",
        "name": "Mine",
        "hostname": "mine.invalid",
        "enabled": True,
    }

    def switch(self, key, enabled, definitions=None):
        definitions = (
            {"c1": dict(self.DEFINITION)} if definitions is None else definitions
        )
        with (
            patch(
                "quasarr.storage.custom_sources.load_definitions",
                return_value=definitions,
            ),
            patch("quasarr.storage.custom_sources.save_definition") as save,
            patch(
                "quasarr.search.sources.templates.get_templates",
                return_value={"ab": object()},
            ),
        ):
            return sites.set_site_enabled(key, enabled), save

    def test_switching_a_custom_site_saves_its_definition_with_the_flag(self):
        error, save = self.switch("C1", False)
        self.assertEqual("", error)
        saved = save.call_args.args[0]
        self.assertFalse(saved["enabled"])
        self.assertEqual("mine.invalid", saved["hostname"])
        error, save = self.switch("c1", True)
        self.assertTrue(save.call_args.args[0]["enabled"])

    def test_switching_a_custom_site_records_the_configured_sites(self):
        with patch.object(sites, "refresh_configured_hostnames") as refresh:
            self.switch("c1", False)
        refresh.assert_called_once_with()

    def test_unknown_and_built_in_sites_are_refused_without_saving(self):
        error, save = self.switch("zz", False)
        self.assertIsNone(error)
        error, save = self.switch("ab", False)
        self.assertEqual(
            "Built-in sites are switched off by removing their address", error
        )
        save.assert_not_called()


class SiteRouteOrderTests(unittest.TestCase):
    def call(self, path, query=""):
        app = Bottle()
        sites.setup_site_routes(app, None)
        captured = {}

        def start_response(status, headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = dict(headers)

        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "SERVER_NAME": "x.invalid",
            "SERVER_PORT": "80",
            "wsgi.url_scheme": "http",
            "wsgi.input": __import__("io").BytesIO(),
        }
        b"".join(app(environ, start_response))
        return captured

    def test_new_is_never_read_as_a_site_key(self):
        result = self.call("/sites/new/reader")
        self.assertTrue(result["status"].startswith("30"))
        self.assertTrue(result["headers"]["Location"].endswith("/sources/custom"))

    def test_the_address_is_passed_on_encoded(self):
        result = self.call("/sites/new/reader", "address=a%20b%26c.invalid")
        self.assertTrue(
            result["headers"]["Location"].endswith(
                "/sources/custom?hostname=a%20b%26c.invalid"
            )
        )


if __name__ == "__main__":
    unittest.main()
