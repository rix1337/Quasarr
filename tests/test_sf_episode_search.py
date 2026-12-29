import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from quasarr.providers.hostname_issues import SiteRateLimitedError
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


def run_search(episode, season_html=SEASON_HTML, season=1):
    """Run _search with a fake session; returns (releases, generate_download_link mock)."""
    link_maker = MagicMock(return_value="http://quasarr.invalid/download/?payload=x")
    with (
        patch.object(sf, "get_recently_searched", return_value={}),
        patch.object(sf, "generate_download_link", link_maker),
        patch.object(sf, "clear_hostname_issue"),
        patch.object(sf, "mark_hostname_issue"),
    ):
        releases = sf.Source()._search(
            fake_shared_state(),
            0.0,
            "5000",
            "Synthetic Show",
            season,
            episode,
            FakeCfSession(season_html),
        )
    return releases, link_maker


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


def with_status(html, **statuses):
    """Add SF's status icon to links, e.g. season_dd="off"; "" is online."""
    for link, status in statuses.items():
        anchor = f'href="/external/2/{link.replace("_", "-")}">'
        html = html.replace(anchor, f'{anchor}<i class="st {status}"></i>')
    return html


def run_download(title, mirrors, season_html=SEASON_HTML, season=1):
    """Run the SF download for a release page; returns the resolved links."""
    return run_download_result(title, mirrors, season_html, season)["links"]


def run_download_result(title, mirrors, season_html=SEASON_HTML, season=1):
    resolve = MagicMock(side_effect=lambda url, *args: url + "/resolved")
    with (
        patch.object(sf_download, "_resolve_sf_redirect", resolve),
        patch.object(sf_download, "mark_hostname_issue"),
    ):
        result = sf_download.Source()._get_download_links(
            fake_shared_state(),
            f"https://sf.invalid/synthetic-show/{season}",
            mirrors,
            title,
            "",
            FakeCfSession(season_html),
        )
    return result


def episode_entry(number, group):
    """A release entry that is a single episode itself, without an episode list."""
    title = f"Synthetic.Show.S01E{number}.German.DL.1080p.WEB.h264-{group}"
    entry = SEASON_HTML.split('<div class="list simple">')[0] + "</div>"
    return entry.replace(SEASON_TITLE, title).replace("season-", f"single{number}-")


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

    def test_offline_and_partial_mirrors_are_skipped(self):
        for status in ("off", "mix"):
            with self.subTest(status=status):
                html = with_status(SEASON_HTML, season_1f="", season_dd=status)
                self.assertEqual(
                    run_download(SEASON_TITLE, ["ddownload", "1fichier"], html),
                    [["https://sf.invalid/external/2/season-1f/resolved", "1fichier"]],
                )

    def test_episode_uses_its_own_status(self):
        html = with_status(SEASON_HTML, season_1f="off", ep2_1f="", ep2_dd="mix")
        self.assertEqual(
            run_download(EPISODE_TITLE, ["ddownload", "1fichier"], html),
            [["https://sf.invalid/external/2/ep2-1f/resolved", "1fichier"]],
        )

    def test_only_offline_mirrors_fail_with_that_reason(self):
        html = with_status(SEASON_HTML, season_1f="", season_dd="off")
        result = run_download_result(SEASON_TITLE, ["ddownload"], html)
        self.assertEqual(result["links"], [])
        self.assertTrue(result["terminal"])
        self.assertIn("offline", str(result["error"]))

    def run_limited(self, limited_answers):
        class LimitedSession(FakeCfSession):
            def get(self, url, *args, **kwargs):
                response = super().get(url, *args, **kwargs)
                if "/api/v1/" in url and len(self.requested_urls) < limited_answers + 2:
                    payload = {"error": "limit reached"}
                    return FakeResponse('{"error":"limit reached"}', payload)
                return response

        with (
            patch(f"{__name__}.FakeCfSession", LimitedSession),
            patch.object(sf_download.time, "sleep") as sleep,
        ):
            try:
                return run_download(SEASON_TITLE, ["ddownload"]), sleep
            except SiteRateLimitedError as e:
                return e, sleep

    def test_short_request_limit_is_waited_out(self):
        links, sleep = self.run_limited(2)
        self.assertEqual(
            links, [["https://sf.invalid/external/2/season-dd/resolved", "ddownload"]]
        )
        self.assertEqual(sleep.call_count, 2)

    def test_lasting_request_limit_is_raised(self):
        result, sleep = self.run_limited(99)
        self.assertIsInstance(result, SiteRateLimitedError)
        self.assertEqual(sleep.call_count, sf_download.RATE_LIMIT_MAX_WAITS)

    def test_limited_redirect_is_not_a_missing_mirror(self):
        class LimitedRedirects(FakeCfSession):
            def get(self, url, *args, **kwargs):
                if "/external/" in url:
                    payload = {"error": "limit reached"}
                    return FakeResponse('{"error":"limit reached"}', payload)
                return super().get(url, *args[:2])

        with (
            patch.object(sf_download, "mark_hostname_issue"),
            patch.object(sf_download.time, "sleep"),
            self.assertRaises(SiteRateLimitedError),
        ):
            sf_download.Source()._get_download_links(
                fake_shared_state(),
                "https://sf.invalid/synthetic-show/1",
                ["ddownload"],
                SEASON_TITLE,
                "",
                LimitedRedirects(),
            )

    def test_release_with_several_groups_is_resolved(self):
        # Search offers the title as the page names it, slash included.
        season_html = SEASON_HTML.replace(SEASON_TITLE, f"{SEASON_TITLE}/OTHER")
        releases, _ = run_search("2", season_html)
        episode_title = releases[0]["details"]["title"]
        self.assertEqual(episode_title, f"{EPISODE_TITLE}/OTHER")

        self.assertEqual(
            run_download(episode_title, ["ddownload"], season_html),
            [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
        )
        self.assertEqual(
            run_download(f"{SEASON_TITLE}/OTHER", ["ddownload"], season_html),
            [["https://sf.invalid/external/2/season-dd/resolved", "ddownload"]],
        )

    def test_release_of_different_groups_is_not_resolved(self):
        season_html = SEASON_HTML.replace(SEASON_TITLE, f"{SEASON_TITLE}/OTHER")
        title = EPISODE_TITLE.replace("-GRP", "-NOPE/ELSE")

        self.assertEqual(run_download(title, ["ddownload"], season_html), [])

    def test_group_with_hyphen_is_resolved(self):
        for season_title in (f"{SEASON_TITLE}-X", f"{SEASON_TITLE}/OTHER-X"):
            with self.subTest(season_title):
                season_html = SEASON_HTML.replace(SEASON_TITLE, season_title)
                releases, _ = run_search("2", season_html)

                self.assertEqual(
                    run_download(
                        releases[0]["details"]["title"], ["ddownload"], season_html
                    ),
                    [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
                )

    def test_single_episode_entries_resolve_only_the_requested_episode(self):
        for group in ("GRP", "GRP/OTHER"):
            with self.subTest(group):
                title = EPISODE_TITLE.replace("GRP", group)
                first = episode_entry("01", group)

                self.assertEqual(
                    run_download(
                        title, ["ddownload"], first + episode_entry("02", group)
                    ),
                    [
                        [
                            "https://sf.invalid/external/2/single02-dd/resolved",
                            "ddownload",
                        ]
                    ],
                )
                self.assertEqual(run_download(title, ["ddownload"], first), [])

    def test_season_is_not_resolved_from_a_single_episode_entry(self):
        self.assertEqual(
            run_download(SEASON_TITLE, ["ddownload"], episode_entry("01", "GRP")), []
        )

    def test_episode_missing_in_pack_does_not_resolve_the_whole_pack(self):
        self.assertEqual(
            run_download(EPISODE_TITLE.replace("E02", "E03"), ["ddownload"]), []
        )
        self.assertEqual(
            run_download(
                EPISODE_TITLE,
                ["ddownload"],
                SEASON_HTML.replace(EPISODE_TWO_MIRRORS, ""),
            ),
            [],
        )

    def test_entry_with_the_exact_title_comes_first(self):
        title = f"{EPISODE_TITLE}/OTHER"
        exact = episode_entry("02", "GRP/OTHER").replace("single02", "exact")

        for season_html in (
            episode_entry("02", "GRP") + exact,
            SEASON_HTML + exact,
        ):
            with self.subTest(season_html):
                self.assertEqual(
                    run_download(title, ["ddownload"], season_html),
                    [["https://sf.invalid/external/2/exact-dd/resolved", "ddownload"]],
                )

    def test_single_episode_entry_is_used_when_the_pack_lacks_the_episode(self):
        pack = SEASON_HTML.replace(EPISODE_TWO_MIRRORS, "")

        self.assertEqual(
            run_download(
                f"{EPISODE_TITLE}/OTHER",
                ["ddownload"],
                pack + episode_entry("02", "GRP"),
            ),
            [["https://sf.invalid/external/2/single02-dd/resolved", "ddownload"]],
        )

    def test_next_entry_is_used_when_the_first_lacks_the_mirror(self):
        exact = episode_entry("02", "GRP").replace(
            "<span>ddownload<", "<span>turbobit<"
        )

        self.assertEqual(
            run_download(EPISODE_TITLE, ["ddownload"], exact + SEASON_HTML),
            [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
        )

    def test_episode_range_is_resolved_only_as_a_whole(self):
        for episodes in ("02-E03", "02E03"):
            for group in ("GRP", "GRP/OTHER"):
                with self.subTest(episodes=episodes, group=group):
                    title = EPISODE_TITLE.replace("02", episodes).replace("GRP", group)
                    entry = episode_entry(episodes, group)

                    self.assertEqual(
                        run_download(title, ["ddownload"], SEASON_HTML + entry),
                        [
                            [
                                f"https://sf.invalid/external/2/single{episodes}-dd/resolved",
                                "ddownload",
                            ]
                        ],
                    )
                    self.assertEqual(run_download(title, ["ddownload"]), [])

    def test_episode_marker_in_the_show_name_is_ignored(self):
        for show in ("Synthetic.S01E01.Show", "S01E01.Synthetic.Show"):
            with self.subTest(show):
                title = EPISODE_TITLE.replace("Synthetic.Show", show)
                single = (
                    episode_entry("01", "GRP") + episode_entry("02", "GRP")
                ).replace("Synthetic.Show", show)
                pack = SEASON_HTML.replace("Synthetic.Show", show)

                self.assertEqual(
                    run_download(title, ["ddownload"], single),
                    [
                        [
                            "https://sf.invalid/external/2/single02-dd/resolved",
                            "ddownload",
                        ]
                    ],
                )
                self.assertEqual(
                    run_download(title, ["ddownload"], pack),
                    [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
                )

    def test_other_variant_does_not_replace_a_listed_release(self):
        variant = SEASON_HTML.replace("WEB.h264", "BluRay.x265").replace(
            "/external/2/", "/external/2/variant-"
        )
        for title in (SEASON_TITLE, EPISODE_TITLE):
            with self.subTest(title):
                listed = SEASON_HTML.replace(">DD<", ">TB<").replace(
                    ">ddownload<", ">turbobit<"
                )
                self.assertEqual(
                    run_download(title, ["ddownload"], variant + listed), []
                )

    def test_resolution_directly_after_the_season_is_resolved(self):
        season_html = SEASON_HTML.replace("S01.German.DL.", "S01.")
        title = EPISODE_TITLE.replace("German.DL.", "")

        self.assertEqual(
            run_download(title, ["ddownload"], season_html),
            [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
        )

    def test_offered_episode_changes_only_the_season_marker(self):
        for pack in (
            SEASON_TITLE.replace("German", "German.DTS5.1"),
            SEASON_TITLE.replace("German", "German.S7"),
            SEASON_TITLE.replace("Show", "Show.S3"),
            SEASON_TITLE.replace("GRP", "GRPS4"),
        ):
            with self.subTest(pack):
                listed = SEASON_HTML.replace(SEASON_TITLE, pack)
                variant = listed.replace("h264", "h265").replace(
                    "/external/2/", "/external/2/variant-"
                )
                releases, _ = run_search("2", listed)
                title = pack.replace(".S01.", ".S01E02.")

                self.assertEqual([r["details"]["title"] for r in releases], [title])
                self.assertEqual(
                    run_download(title, ["ddownload"], variant + listed),
                    [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
                )

    def test_year_season_episode_is_offered_and_resolved(self):
        season_html = SEASON_HTML.replace(".S01.", ".S2024.")
        releases, _ = run_search("2", season_html, season=2024)
        title = EPISODE_TITLE.replace("S01", "S2024")

        self.assertEqual([r["details"]["title"] for r in releases], [title])
        self.assertEqual(
            run_download(title, ["ddownload"], season_html, season=2024),
            [["https://sf.invalid/external/2/ep2-dd/resolved", "ddownload"]],
        )

    def test_release_without_resolution_is_resolved(self):
        season_html = SEASON_HTML.replace("1080p.WEB.h264", "DVDRip.x264")
        for episode, link in ((None, "season-dd"), ("2", "ep2-dd")):
            with self.subTest(episode=episode):
                releases, _ = run_search(episode, season_html)
                title = releases[0]["details"]["title"]

                self.assertEqual(
                    run_download(title, ["ddownload"], season_html),
                    [[f"https://sf.invalid/external/2/{link}/resolved", "ddownload"]],
                )
                # A release with another resolution is no substitute.
                self.assertEqual(run_download(title, ["ddownload"]), [])

    def test_release_without_group_is_resolved(self):
        pack = SEASON_TITLE.replace("WEB.h264-GRP", "WEB-DL.DDP5.1.x264")
        listed = SEASON_HTML.replace(SEASON_TITLE, pack)
        # The same release of a group and another one without a group.
        others = "".join(
            SEASON_HTML.replace(SEASON_TITLE, name).replace(
                "/external/2/", "/external/2/other-"
            )
            for name in (f"{pack}-GRP", pack.replace("x264", "x265"))
        )
        for episode, link in ((None, "season-dd"), ("2", "ep2-dd")):
            with self.subTest(episode=episode):
                releases, _ = run_search(episode, listed)
                title = releases[0]["details"]["title"]

                self.assertEqual(
                    run_download(title, ["ddownload"], others + listed),
                    [[f"https://sf.invalid/external/2/{link}/resolved", "ddownload"]],
                )
                # Without a common group, neither of the others is a substitute.
                self.assertEqual(run_download(title, ["ddownload"], others), [])
                self.assertEqual(
                    run_download(f"{title}-GRP", ["ddownload"], listed), []
                )


if __name__ == "__main__":
    unittest.main()
