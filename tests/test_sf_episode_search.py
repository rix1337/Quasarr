import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from quasarr.search.sources.templates.sf import download as sf_download
from quasarr.search.sources.templates.sf import search as sf

EPISODE_TWO_MIRRORS = """<div class="row">
<a class="dlb row" href="/external/2/ep2-1f"><div class="col"><span>1F</span></div></a>
<a class="dlb row" href="/external/2/ep2-dd"><div class="col"><span>DD</span></div></a>
</div>"""

SEASON_HTML = f"""
<div class="entry">
<div class="row">
<div class="col">
<h3><label class="opn" for="se1"></label>Staffel 1
<span class="morespec">1080p | 8 GB</span><span class="grouptag">GRP</span></h3>
<small>Synthetic.Show.S01.German.DL.1080p.WEB.h264-GRP</small>
</div>
</div>
<div class="row">
<a class="dlb row" href="/external/2/season-1f"><div class="col"><span>1fichier</span></div></a>
<a class="dlb row" href="/external/2/season-dd"><div class="col"><span>ddownload</span></div></a>
</div>
<div class="list simple">
<div class="row head"><div>Nr.</div><div>Titel</div><div>Download</div></div>
<div class="row"><div>1.</div><div>Synthetic Episode One</div>
<div class="row">
<a class="dlb row" href="/external/2/ep1-1f"><div class="col"><span>1F</span></div></a>
<a class="dlb row" href="/external/2/ep1-dd"><div class="col"><span>DD</span></div></a>
</div>
</div>
<div class="row"><div>2.</div><div>Synthetic Episode Two</div>
{EPISODE_TWO_MIRRORS}
</div>
</div>
</div>
"""

SERIES_PAGE = """
<html><body>
<a href="https://www.imdb.com/title/tt1234567/">IMDb</a>
<script>initSeason('synthetic-season-id', 1);</script>
</body></html>
"""

SEARCH_API_PAYLOAD = {
    "result": [{"title": "Synthetic Show", "url_id": "synthetic-show"}]
}

SEASON_TITLE = "Synthetic.Show.S01.German.DL.1080p.WEB.h264-GRP"
EPISODE_TITLE = "Synthetic.Show.S01E02.German.DL.1080p.WEB.h264-GRP"


class FakeResponse:
    def __init__(self, text="", payload=None):
        self.text = text
        self.status_code = 200
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeCfSession:
    """Serves the three requests _search makes: search API, series page, season API."""

    def __init__(self, season_html=SEASON_HTML):
        self.season_html = season_html
        self.requested_urls = []

    def get(self, url, headers, timeout, request_get=None):
        self.requested_urls.append(url)
        if "/api/v2/search" in url:
            return FakeResponse(payload=SEARCH_API_PAYLOAD)
        if "/api/v1/" in url:
            return FakeResponse(payload={"html": self.season_html})
        return FakeResponse(text=SERIES_PAGE)


def fake_shared_state():
    return SimpleNamespace(
        values={
            "config": lambda section: {"sf": "sf.invalid"},
            "user_agent": "UA",
        },
        update=lambda *args, **kwargs: None,
    )


def remembering_shared_state():
    """Like the real one, keeps what update() stores for the next search."""
    state = fake_shared_state()
    state.update = state.values.__setitem__
    return state


def run_search(episode, season_html=SEASON_HTML, state=None):
    """Run _search with a fake session; returns (releases, generate_download_link mock)."""
    link_maker = MagicMock(return_value="http://quasarr.invalid/download/?payload=x")
    with (
        patch.object(sf, "get_recently_searched", return_value={}),
        patch.object(sf, "generate_download_link", link_maker),
        patch.object(sf, "clear_hostname_issue"),
        patch.object(sf, "mark_hostname_issue"),
    ):
        releases = sf.Source()._search(
            state or fake_shared_state(),
            0.0,
            "5000",
            "Synthetic Show",
            1,
            episode,
            FakeCfSession(season_html),
        )
    return releases, link_maker


def search_date_at(state, now, episode=None):
    """Date a search at the given time reports for the one release it finds."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    with patch.object(sf, "datetime", Clock):
        releases, _ = run_search(episode, state=state)
    return releases[0]["details"]["date"]


class SfEpisodeSearchTests(unittest.TestCase):
    def _source_passed_to_download_link(self, link_maker):
        # generate_download_link(shared_state, title, source, mb, password, ...)
        return link_maker.call_args.args[2]

    def test_string_episode_yields_per_episode_release(self):
        # Sonarr's newznab "ep" parameter arrives as a STRING (it comes straight
        # from request.query.ep and is never coerced on the way in). Formatting
        # it with :02d without an int() cast raises ValueError, which the broad
        # except swallowed - silently dropping the entire release, so every
        # episode search returned nothing at all.
        releases, link_maker = run_search("2")

        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["details"]["title"], EPISODE_TITLE)
        # The release page is passed on so the download picks the mirror.
        self.assertEqual(
            self._source_passed_to_download_link(link_maker),
            "https://sf.invalid/synthetic-show/1",
        )

    def test_int_episode_yields_same_result_as_string(self):
        # The q-as-episode code path in api/arr hands over an int, so both types
        # reach this code and must behave identically.
        releases, link_maker = run_search(2)

        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["details"]["title"], EPISODE_TITLE)
        self.assertEqual(
            self._source_passed_to_download_link(link_maker),
            "https://sf.invalid/synthetic-show/1",
        )

    def test_episode_release_size_is_pack_size_divided_by_episode_count(self):
        # The pack advertises one size for all episodes; a single-episode
        # release must report its share (8 GB / 2 episodes = 4 GB).
        releases, _ = run_search("2")

        self.assertEqual(releases[0]["details"]["size"], 4096 * 1024 * 1024)

    def test_episode_row_without_mirrors_is_not_offered(self):
        season_html = SEASON_HTML.replace(EPISODE_TWO_MIRRORS, "")

        releases, link_maker = run_search("2", season_html)

        self.assertEqual(releases, [])
        link_maker.assert_not_called()

    def test_season_search_still_returns_the_full_pack(self):
        # Without an episode the title keeps its plain S01 form.
        releases, link_maker = run_search(None)

        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["details"]["title"], SEASON_TITLE)
        self.assertEqual(
            self._source_passed_to_download_link(link_maker),
            "https://sf.invalid/synthetic-show/1",
        )


class SfSearchDateTests(unittest.TestCase):
    def test_later_searches_report_the_date_of_the_first(self):
        # Sonarr and Radarr recognize a blocklisted release by its title and
        # publish date. SF lists no date for search results, and a stand-in
        # that moved with every search made a failed release look new, so it
        # was grabbed again.
        state = remembering_shared_state()

        first = search_date_at(state, datetime(2030, 1, 1, 12, 0, 0))
        minutes_later = search_date_at(state, datetime(2030, 1, 1, 12, 7, 0))
        weeks_later = search_date_at(state, datetime(2030, 1, 22, 9, 30, 0))
        after_those_weeks = search_date_at(state, datetime(2030, 2, 12, 9, 30, 0))

        self.assertEqual(first, "2030-01-01 11:00:00")
        self.assertEqual(minutes_later, first)
        self.assertEqual(weeks_later, first)
        # Still the first date: the limit counts from the last search.
        self.assertEqual(after_those_weeks, first)

    def test_each_release_keeps_its_own_date(self):
        state = remembering_shared_state()

        season = search_date_at(state, datetime(2030, 1, 1, 12, 0, 0))
        episode = search_date_at(state, datetime(2030, 1, 1, 15, 0, 0), episode="2")
        season_again = search_date_at(state, datetime(2030, 1, 1, 18, 0, 0))

        self.assertEqual(season, "2030-01-01 11:00:00")
        self.assertEqual(episode, "2030-01-01 14:00:00")
        self.assertEqual(season_again, season)

    def test_release_not_found_for_a_month_starts_over(self):
        state = remembering_shared_state()

        search_date_at(state, datetime(2030, 1, 1, 12, 0, 0))
        much_later = search_date_at(state, datetime(2030, 2, 1, 12, 0, 0))

        self.assertEqual(much_later, "2030-02-01 11:00:00")
        self.assertEqual(list(state.values[sf.FIRST_SEEN_CONTEXT]), [SEASON_TITLE])


def run_download(title, mirrors):
    """Run the SF download for a release page; returns the redirect that was resolved."""
    resolve = MagicMock(side_effect=lambda url, *args: url + "/resolved")
    with (
        patch.object(sf_download, "_resolve_sf_redirect", resolve),
        patch.object(sf_download, "mark_hostname_issue"),
    ):
        result = sf_download.Source()._get_download_links(
            fake_shared_state(),
            "https://sf.invalid/synthetic-show/1",
            mirrors,
            title,
            "",
            FakeCfSession(),
        )
    return result["links"]


class SfDownloadMirrorPriorityTests(unittest.TestCase):
    def test_season_returns_every_whitelisted_mirror_by_priority(self):
        self.assertEqual(
            run_download(SEASON_TITLE, ["rapidgator", "ddownload", "1fichier"]),
            [
                ["https://sf.invalid/external/2/season-dd/resolved", "ddownload"],
                ["https://sf.invalid/external/2/season-1f/resolved", "1fichier"],
            ],
        )

    def test_episode_uses_its_own_container_by_priority(self):
        self.assertEqual(
            run_download(EPISODE_TITLE, ["ddownload"]),
            [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
        )

    def test_no_whitelisted_mirror_yields_no_link(self):
        self.assertEqual(run_download(SEASON_TITLE, ["rapidgator"]), [])

    def test_without_mirrors_every_link_is_used(self):
        self.assertEqual(
            run_download(SEASON_TITLE, []),
            [
                ["https://sf.invalid/external/2/season-1f/resolved", "1fichier"],
                ["https://sf.invalid/external/2/season-dd/resolved", "ddownload"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
