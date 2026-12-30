# -*- coding: utf-8 -*-

import unittest
from datetime import date, timedelta
from unittest.mock import patch

import requests
from urllib3.exceptions import MaxRetryError, NameResolutionError

from quasarr.providers.cloudflare import BrowserSolverError
from quasarr.providers.hostname_issues import SiteUnreachableError, mark_hostname_issue
from quasarr.providers.statistics import HISTORY_DAYS, StatsHelper


def _http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} Server Error", response=response)


class FakeDb:
    def __init__(self, rows):
        self.rows = rows

    def retrieve(self, key):
        return self.rows.get(key)

    def store(self, key, value):
        self.rows[key] = value

    update_store = store

    def increment(self, key, count=1, *, marker=None):
        if marker is not None:
            if marker[0] in self.rows:
                return False
            self.store(*marker)
        self.store(key, str(int(self.rows.get(key, 0)) + count))
        return True

    def update_many(self, values, *, delete=()):
        for key in delete:
            self.delete(key)
        self.rows.update(values)

    def delete(self, key):
        self.rows.pop(key, None)

    def retrieve_all_titles(self):
        return [[k, v] for k, v in self.rows.items()] or None


class StatsHistoryTests(unittest.TestCase):
    def make_helper(self):
        rows = {}
        shared_state = type("S", (), {"values": {"database": lambda _t: FakeDb(rows)}})
        return StatsHelper(shared_state), rows

    def test_increment_bumps_today(self):
        helper, rows = self.make_helper()
        helper.increment_package_with_links(["a", "b"])
        helper.increment_failed_downloads()
        helper.increment_captcha_decryptions_manual()
        helper.increment_failed_decryptions_automatic()
        helper.increment_failed_decryptions_manual()
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            history = helper.get_history()

        self.assertEqual(len(history["days"]), HISTORY_DAYS)
        self.assertEqual(history["series"]["packages"][-1], 1)
        self.assertEqual(history["series"]["failed"][-1], 1)
        self.assertEqual(history["series"]["manual"][-1], 1)
        self.assertEqual(history["series"]["auto"][-1], 0)
        self.assertEqual(history["series"]["decrypt_failed"][-1], 2)

    def test_hostname_availability_series(self):
        helper, rows = self.make_helper()
        today = date.today().isoformat()
        rows[f"issue:{today}:xx"] = "1"
        rows[f"issue:{today}:yy"] = "1"
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            history = helper.get_history()

        self.assertEqual(history["issues"][-1], 2)
        self.assertEqual(history["issue_hosts"][-1], ["XX", "YY"])
        self.assertEqual(history["issue_hosts"][0], [])
        self.assertEqual(history["issues"][0], 0)
        self.assertEqual(history["hosts"], [None] * HISTORY_DAYS)

    def test_configured_sites_are_carried_forward_from_their_snapshot(self):
        helper, rows = self.make_helper()
        for offset, names in ((5, ("xx",)), (2, ("xx", "yy"))):
            day = (date.today() - timedelta(days=offset)).isoformat()
            rows[f"hostkeys:{day}:_"] = "1"
            for name in names:
                rows[f"hostkeys:{day}:{name}"] = "1"
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            configured = helper.get_history()["configured"]

        # before the first keyed snapshot nothing is known
        self.assertEqual([None] * (HISTORY_DAYS - 6), configured[: HISTORY_DAYS - 6])
        self.assertEqual(["XX"], configured[HISTORY_DAYS - 6])
        self.assertEqual(["XX"], configured[HISTORY_DAYS - 4])
        self.assertEqual(["XX", "YY"], configured[HISTORY_DAYS - 3])
        self.assertEqual(["XX", "YY"], configured[-1])

    def test_timeouts_are_counted_apart_from_errors(self):
        helper, rows = self.make_helper()
        today = date.today().isoformat()
        rows[f"issue:{today}:xx"] = "1"
        rows[f"timeout:{today}:xx"] = "1"
        rows[f"timeout:{today}:yy"] = "1"
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            history = helper.get_history()

        # a host with an error that day is not also counted as a timeout
        self.assertEqual(history["issue_hosts"][-1], ["XX"])
        self.assertEqual(history["timeout_hosts"][-1], ["YY"])
        self.assertEqual(history["timeouts"][-1], 1)
        self.assertEqual(history["timeouts"][0], 0)

    def test_mark_hostname_issue_classifies_timeouts(self):
        rows = {}
        db = FakeDb(rows)
        temporary = {
            "ta": requests.ReadTimeout("Read timed out"),
            "tb": _http_error(522),
            "tc": _http_error(503),
            "td": requests.ConnectionError("Remote end closed connection"),
            "te": BrowserSolverError("Error communicating with browser solver"),
            "tf": SiteUnreachableError("Request limit reached"),
            "tg": requests.ConnectionError(
                MaxRetryError(
                    None, "/", NameResolutionError("source.invalid", None, OSError())
                )
            ),
        }
        errors = {
            "ea": _http_error(403),
            "ef": _http_error(401),
            "ec": "Login rejected",
            # text that only mentions a timeout is not one
            "ed": "Read timed out",
        }
        with (
            patch("quasarr.providers.hostname_issues._get_db", return_value=db),
            patch("quasarr.providers.hostname_issues.record_configured_hostnames"),
            patch("quasarr.providers.statistics.record_configured_hostnames"),
        ):
            for key, failure in temporary.items():
                mark_hostname_issue(key, "search", failure)
            for key, failure in errors.items():
                mark_hostname_issue(key, "search", failure)

        today = date.today().isoformat()
        for key in temporary:
            self.assertIn(f"timeout:{today}:{key}", rows, key)
            self.assertNotIn(f"issue:{today}:{key}", rows, key)
        for key in errors:
            self.assertIn(f"issue:{today}:{key}", rows, key)
            self.assertNotIn(f"timeout:{today}:{key}", rows, key)

    def test_hostname_count_carries_forward(self):
        helper, rows = self.make_helper()
        start = (date.today() - timedelta(days=10)).isoformat()
        rows[f"hosts:{start}:n"] = "7"
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            history = helper.get_history()

        # unknown before the first snapshot, carried forward after it
        self.assertEqual(history["hosts"], [None] * 19 + [7] * 11)

    def test_hostname_count_keeps_history_across_changes(self):
        helper, rows = self.make_helper()
        for offset, count in ((20, 5), (10, 8)):
            day = (date.today() - timedelta(days=offset)).isoformat()
            rows[f"hosts:{day}:n"] = str(count)
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            hosts = helper.get_history()["hosts"]

        self.assertEqual(hosts[9:19], [5] * 10)
        self.assertEqual(hosts[19:], [8] * 11)

    def test_first_write_of_day_snapshots_hostnames(self):
        helper, _ = self.make_helper()
        with patch(
            "quasarr.providers.statistics.record_configured_hostnames"
        ) as record:
            helper.increment_failed_downloads()
            helper.increment_failed_downloads()

        record.assert_called_once()

    def test_old_rows_are_pruned(self):
        helper, rows = self.make_helper()
        old = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
        rows[f"day:{old}:packages"] = "5"
        helper.increment_package_with_links(["a"])

        # first write of the day pruned it
        self.assertNotIn(f"day:{old}:packages", rows)
        self.assertIn(f"pruned:{date.today().isoformat()}", rows)

    def test_package_error_counts_once_per_package(self):
        helper, rows = self.make_helper()
        for _ in range(3):
            helper.record_failed_package("Quasarr_tv_aaa")
        helper.record_failed_package("Quasarr_tv_bbb")
        with patch("quasarr.providers.statistics.record_configured_hostnames"):
            history = helper.get_history()

        self.assertEqual(history["series"]["failed"][-1], 2)

    def test_package_error_marker_expires_with_the_window(self):
        helper, rows = self.make_helper()
        old = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
        rows["failedpkg:Quasarr_tv_old"] = old
        helper.prune()

        self.assertNotIn("failedpkg:Quasarr_tv_old", rows)

    def test_prune_runs_once_per_day(self):
        helper, rows = self.make_helper()
        helper.increment_failed_downloads()
        old = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
        rows[f"day:{old}:packages"] = "5"
        helper.increment_failed_downloads()

        self.assertIn(f"day:{old}:packages", rows)

    def test_legacy_lifetime_counters_are_removed(self):
        rows = {"packages_downloaded": "9", "links_processed": "4"}
        shared_state = type("S", (), {"values": {"database": lambda _t: FakeDb(rows)}})
        StatsHelper(shared_state).prune()

        self.assertNotIn("packages_downloaded", rows)
        self.assertNotIn("links_processed", rows)


if __name__ == "__main__":
    unittest.main()
