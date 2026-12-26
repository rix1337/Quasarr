import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from quasarr.constants import SEARCH_CAT_MOVIES
from quasarr.providers.utils import get_recently_searched
from quasarr.search.sources.templates.al import search as al
from quasarr.search.sources.templates.sf import search as sf


class _RecordingSharedState:
    def __init__(self, initial=None):
        self.values = dict(initial or {})
        self.updates = []

    def update(self, key, value):
        self.updates.append((key, dict(value) if isinstance(value, dict) else value))
        self.values[key] = value


class RecentlySearchedPruningTests(unittest.TestCase):
    def test_persists_pruned_expired_entries_and_skips_write_when_clean(self):
        now = datetime.now()
        state = _RecordingSharedState(
            {
                "recents_al": {
                    "https://source.invalid/old": {
                        "timestamp": now - timedelta(seconds=120),
                        "html": "<old>",
                    },
                    "https://source.invalid/fresh": {
                        "timestamp": now - timedelta(seconds=5),
                        "html": "<fresh>",
                    },
                }
            }
        )

        # First call prunes the expired entry and writes back once.
        pruned = get_recently_searched(state, "recents_al", 60)
        self.assertEqual(["https://source.invalid/fresh"], list(pruned.keys()))
        self.assertEqual(1, len(state.updates))
        self.assertEqual(
            ["https://source.invalid/fresh"], list(state.values["recents_al"].keys())
        )

        # Second call has nothing expired and must not write back.
        again = get_recently_searched(state, "recents_al", 60)
        self.assertEqual(["https://source.invalid/fresh"], list(again.keys()))
        self.assertEqual(1, len(state.updates))


class AlSearchBudgetAndCacheTests(unittest.TestCase):
    def _make_state(self, recents=None):
        return _RecordingSharedState(
            {
                "config": lambda section: {"al": "source.invalid"},
                "user_agent": "UA",
                "recents_al": dict(recents or {}),
            }
        )

    def test_cache_hit_does_not_rewrite_shared_state(self):
        listing_html = """
        <div class="panel panel-default"><div class="panel-body">
          <h4 class="title-list"><a href="https://source.invalid/media/item-1">Invented Feature</a></h4>
          <div class="label-group"><a href="/anime-movies">Movie</a></div>
        </div></div>
        """
        details_html = """
        <div id="download_1"><table>
          <tr><th><i class="fa fa-info"></i></th><td>Invented.Feature.1080p.WEB-DL-GRP</td></tr>
          <tr><th><i class="fa fa-calendar-alt"></i></th><td class="modified">23.09.2025 14:15</td></tr>
          <tr><th><i class="fa fa-hdd"></i></th><td>1.5 GB</td></tr>
        </table></div>
        """

        class Response:
            history = []

            def __init__(self, text):
                self.text = text
                self.content = text.encode()

            def raise_for_status(self):
                return None

        state = self._make_state(
            {
                "https://source.invalid/media/item-1": {
                    "timestamp": datetime.now(),
                    "html": details_html,
                }
            }
        )
        fetched_urls = []

        def fake_fetch(_state, method, target_url, **_kwargs):
            fetched_urls.append(target_url)
            if "/search?" in target_url:
                return Response(listing_html)
            raise AssertionError(f"unexpected detail fetch: {target_url}")

        with (
            patch.object(al, "fetch_via_requests_session", fake_fetch),
            patch.object(al, "generate_download_link", return_value="synthetic-link"),
            patch.object(al, "clear_hostname_issue"),
            patch.object(al, "mark_hostname_issue"),
            patch.object(al, "invalidate_session"),
        ):
            releases = al.Source().search(
                state, time.time(), SEARCH_CAT_MOVIES, search_string="Invented Feature"
            )

        self.assertEqual(1, len(releases))
        self.assertEqual(1, len(fetched_urls))
        self.assertEqual([], state.updates)

    def test_stops_fetching_remaining_results_after_search_budget_expires(self):
        listing_html = """
        <div class="panel panel-default"><div class="panel-body">
          <h4 class="title-list"><a href="https://source.invalid/media/item-1">Invented Feature 1</a></h4>
          <div class="label-group"><a href="/anime-movies">Movie</a></div>
        </div></div>
        <div class="panel panel-default"><div class="panel-body">
          <h4 class="title-list"><a href="https://source.invalid/media/item-2">Invented Feature 2</a></h4>
          <div class="label-group"><a href="/anime-movies">Movie</a></div>
        </div></div>
        """
        details_html = """
        <div id="download_1"><table>
          <tr><th><i class="fa fa-info"></i></th><td>Invented.Feature.1080p.WEB-DL-GRP</td></tr>
          <tr><th><i class="fa fa-calendar-alt"></i></th><td class="modified">23.09.2025 14:15</td></tr>
          <tr><th><i class="fa fa-hdd"></i></th><td>1.5 GB</td></tr>
        </table></div>
        """

        class Response:
            history = []

            def __init__(self, text):
                self.text = text
                self.content = text.encode()

            def raise_for_status(self):
                return None

        state = self._make_state()
        fetched_urls = []
        clock = [1000.0]

        def fake_fetch(_state, method, target_url, **_kwargs):
            fetched_urls.append(target_url)
            if "/search?" in target_url:
                return Response(listing_html)
            # Simulate first detail fetch consuming the remaining budget.
            clock[0] = 1070.0
            return Response(details_html)

        with (
            patch.object(al.time, "time", side_effect=lambda: clock[0]),
            patch.object(al, "SEARCH_FANOUT_DEADLINE_SECONDS", 60),
            patch.object(al, "fetch_via_requests_session", fake_fetch),
            patch.object(al, "generate_download_link", return_value="synthetic-link"),
            patch.object(al, "clear_hostname_issue"),
            patch.object(al, "mark_hostname_issue"),
            patch.object(al, "invalidate_session"),
        ):
            releases = al.Source().search(
                state, 1000.0, SEARCH_CAT_MOVIES, search_string="Invented Feature"
            )

        self.assertEqual(1, len(releases))
        self.assertNotIn("https://source.invalid/media/item-2", fetched_urls)


class SfSearchBudgetTests(unittest.TestCase):
    def test_stops_fetching_remaining_series_after_search_budget_expires(self):
        class FakeResponse:
            def __init__(self, text="", payload=None):
                self.text = text
                self._payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self._payload

        clock = [1000.0]
        requested_urls = []

        class FakeSession:
            def get(self, url, headers, timeout, request_get=None):
                requested_urls.append((url, timeout))
                if "/api/v2/search" in url:
                    return FakeResponse(
                        payload={
                            "result": [
                                {"title": "Synthetic Show", "url_id": "show-1"},
                                {"title": "Synthetic Show 2", "url_id": "show-2"},
                            ]
                        }
                    )
                if "show-1" in url:
                    # First series fetch exhausts the search budget.
                    clock[0] = 1070.0
                    return FakeResponse(
                        text='<a href="https://www.imdb.com/title/tt1234567/">IMDb</a>'
                        "<script>initSeason('tok1', 1);</script>"
                    )
                raise AssertionError(f"unexpected request after budget spent: {url}")

        state = SimpleNamespace(
            values={
                "config": lambda section: {"sf": "sf.invalid"},
                "user_agent": "UA",
            },
            update=MagicMock(),
        )

        with (
            patch.object(sf.time, "time", side_effect=lambda: clock[0]),
            patch.object(sf, "SEARCH_FANOUT_DEADLINE_SECONDS", 60),
            patch.object(sf, "get_recently_searched", return_value={}),
            patch.object(sf, "clear_hostname_issue"),
            patch.object(sf, "mark_hostname_issue"),
        ):
            releases = sf.Source()._search(
                state, 1000.0, "5000", "Synthetic Show", 1, None, FakeSession()
            )

        self.assertEqual([], releases)
        self.assertEqual(2, len(requested_urls))
        self.assertTrue(all("show-2" not in url for url, _ in requested_urls))


if __name__ == "__main__":
    unittest.main()
