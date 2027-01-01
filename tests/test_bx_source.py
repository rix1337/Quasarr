# -*- coding: utf-8 -*-

import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

import requests
from bs4 import BeautifulSoup

from quasarr.constants import (
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
)
from quasarr.providers import shared_state as global_shared_state
from quasarr.providers.sessions.bx import (
    create_and_persist_session,
    fetch_via_requests_session,
)
from quasarr.search.sources import templates
from quasarr.search.sources.templates.bx.download import (
    Source as DownloadSource,
)
from quasarr.search.sources.templates.bx.download import (
    _extract_password_from_post,
)
from quasarr.search.sources.templates.bx.search import (
    AUDIO_NODES,
    MOVIE_NODES,
)
from quasarr.search.sources.templates.bx.search import (
    Source as SearchSource,
)
from quasarr.storage.config import Config
from quasarr.storage.setup.hostnames import check_credentials
from quasarr.storage.sqlite_database import DataBase


class FakeResponse:
    def __init__(
        self, text="", status_code=200, headers=None, url="https://bx.invalid/"
    ):
        self.text = text
        self.content = text.encode("utf-8")
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self.url = url

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.HTTPError(f"HTTP {self.status_code}")
            err.response = self
            raise err


class FakeConfigSection:
    def __init__(self, data):
        self.data = dict(data)
        self.saved = []

    def get(self, key):
        return self.data.get(key)

    def save(self, key, value):
        self.data[key] = value
        self.saved.append((key, value))


def make_shared_state(host="bx.invalid", user="unituser", password="unitpass"):
    bx_section = FakeConfigSection({"user": user, "password": password})
    hostnames_section = FakeConfigSection({"bx": host})
    sessions_db = MagicMock()
    sessions_db.retrieve.return_value = None
    skip_login_db = MagicMock()
    skip_login_db.retrieve.return_value = None

    def config(section):
        if section == "Hostnames":
            return hostnames_section
        if section == "BX":
            return bx_section
        return FakeConfigSection({})

    def database(table):
        if table == "skip_login":
            return skip_login_db
        return sessions_db

    return SimpleNamespace(
        values={
            "config": config,
            "user_agent": "UnitTestAgent/1.0",
            "database": database,
            "internal_address": "http://127.0.0.1:8080",
        }
    )


class BxTemplateRegistryTests(unittest.TestCase):
    def test_bx_is_registered_as_login_required_bundled_template(self):
        all_templates = templates.get_templates()
        self.assertIn("bx", all_templates)
        bx = all_templates["bx"]
        self.assertEqual("de", bx.language)
        self.assertTrue(bx.requires_login)
        self.assertTrue(bx.requires_account)
        self.assertFalse(bx.requires_browser_solver)
        self.assertEqual([2000, 3000, 5000], bx.supported_categories)


class BxSessionTests(unittest.TestCase):
    def test_login_extracts_csrf_token_verifies_and_persists_session(self):
        state = make_shared_state()
        session = MagicMock(spec=requests.Session)
        session.headers = {}
        session.get.side_effect = [
            FakeResponse(
                '<form><input type="hidden" name="_xfToken" value="csrf-abc"></form>'
            ),
            FakeResponse('<html data-logged-in="true"><body>OK</body></html>'),
        ]
        session.post.return_value = FakeResponse("ok")

        with (
            patch(
                "quasarr.providers.sessions.bx.requests.Session", return_value=session
            ),
            patch(
                "quasarr.providers.sessions.bx.pickle.dumps", return_value=b"serialized"
            ),
            patch("quasarr.providers.sessions.bx.clear_hostname_issue") as clear_issue,
            patch("quasarr.providers.sessions.bx.mark_hostname_issue") as mark_issue,
        ):
            result = create_and_persist_session(state)

        self.assertIs(result, session)
        session.post.assert_called_once_with(
            "https://bx.invalid/login/login",
            data={
                "login": "unituser",
                "password": "unitpass",
                "_xfToken": "csrf-abc",
                "remember": "1",
                "_xfRedirect": "https://bx.invalid/",
            },
            timeout=ANY,
        )
        state.values["database"]("sessions").update_store.assert_called_once_with(
            "bx", ANY
        )
        clear_issue.assert_called_once_with("bx")
        mark_issue.assert_not_called()

    def test_login_fails_when_verification_page_is_not_logged_in(self):
        state = make_shared_state()
        session = MagicMock(spec=requests.Session)
        session.headers = {}
        session.get.side_effect = [
            FakeResponse('<form><input name="_xfToken" value="csrf-abc"></form>'),
            FakeResponse('<html data-logged-in="false"><body>Guest</body></html>'),
        ]
        session.post.return_value = FakeResponse("ok")

        with (
            patch(
                "quasarr.providers.sessions.bx.requests.Session", return_value=session
            ),
            patch("quasarr.providers.sessions.bx.clear_hostname_issue") as clear_issue,
            patch("quasarr.providers.sessions.bx.mark_hostname_issue") as mark_issue,
        ):
            result = create_and_persist_session(state)

        self.assertIsNone(result)
        clear_issue.assert_not_called()
        mark_issue.assert_called_once()

    def test_login_missing_csrf_token_marks_issue(self):
        state = make_shared_state()
        session = MagicMock(spec=requests.Session)
        session.headers = {}
        session.get.return_value = FakeResponse('<html data-logged-in="false"></html>')

        with (
            patch(
                "quasarr.providers.sessions.bx.requests.Session", return_value=session
            ),
            patch("quasarr.providers.sessions.bx.mark_hostname_issue") as mark_issue,
        ):
            result = create_and_persist_session(state)

        self.assertIsNone(result)
        session.post.assert_not_called()
        mark_issue.assert_called_once()

    def test_fetch_relogins_once_when_cached_session_gets_403(self):
        state = make_shared_state()
        stale_session = MagicMock(spec=requests.Session)
        stale_session.get.return_value = FakeResponse("Forbidden", status_code=403)
        fresh_session = MagicMock(spec=requests.Session)
        fresh_session.get.return_value = FakeResponse(
            '<html data-logged-in="true">ok</html>'
        )

        with (
            patch(
                "quasarr.providers.sessions.bx.retrieve_and_validate_session",
                return_value=stale_session,
            ),
            patch(
                "quasarr.providers.sessions.bx.create_and_persist_session",
                return_value=fresh_session,
            ) as relogin,
            patch("quasarr.providers.sessions.bx._persist_session_to_db"),
        ):
            resp = fetch_via_requests_session(
                state, "GET", "https://bx.invalid/search/"
            )

        self.assertEqual(200, resp.status_code)
        relogin.assert_called_once_with(state)
        state.values["database"]("sessions").delete.assert_called_once_with("bx")

    def test_check_credentials_routes_bx_and_restores_previous_values_on_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            old_values = dict(global_shared_state.values)
            try:
                global_shared_state.values["configfile"] = f"{tmpdir}/Quasarr.ini"
                global_shared_state.values["dbfile"] = f"{tmpdir}/Quasarr.db"
                cfg = Config("BX")
                cfg.save("user", "prev_user")
                cfg.save("password", "prev_pass")
                DataBase("skip_login").update_store("bx", "true")

                fake_req = SimpleNamespace(
                    json={"user": "bad_user", "password": "bad_pass"}
                )
                with (
                    patch("quasarr.storage.setup.hostnames.request", fake_req),
                    patch(
                        "quasarr.providers.sessions.bx.create_and_persist_session",
                        return_value=None,
                    ),
                ):
                    failed = check_credentials(global_shared_state, "bx")

                self.assertFalse(failed["success"])
                self.assertEqual("prev_user", Config("BX").get("user"))
                self.assertEqual("prev_pass", Config("BX").get("password"))
                self.assertEqual("true", DataBase("skip_login").retrieve("bx"))

                good_req = SimpleNamespace(
                    json={"user": "ok_user", "password": "ok_pass"}
                )
                with (
                    patch("quasarr.storage.setup.hostnames.request", good_req),
                    patch(
                        "quasarr.providers.sessions.bx.create_and_persist_session",
                        return_value=MagicMock(),
                    ),
                ):
                    ok = check_credentials(global_shared_state, "bx")

                self.assertTrue(ok["success"])
                self.assertEqual("ok_user", Config("BX").get("user"))
                self.assertIsNone(DataBase("skip_login").retrieve("bx"))
            finally:
                global_shared_state.values.clear()
                global_shared_state.values.update(old_values)


class BxFeedAndSearchTests(unittest.TestCase):
    def test_feed_skips_sticky_strips_unread_normalizes_tokens_and_separates_categories(
        self,
    ):
        state = make_shared_state()
        listing_html = """
        <div class="structItemContainer">
          <div class="structItem structItem--thread is-sticky">
            <div class="structItem-title">
              <a href="/thema/forum-rules-2026-1080p-x264.1/">Forum Rules 2026 1080p x264</a>
            </div>
          </div>
          <div class="structItem structItem--thread">
            <div class="structItem-title">
              <a class="labelLink" href="/forum/4k-uhd.156/?prefix_id=3"><span class="label">2160p</span></a>
              <a href="/thema/synthetic-movie-2026.101/unread">Synthetic Movie 2026 German DL 2160p WEB - DL DDP5 1 H 265 - GRP</a>
            </div>
            <div class="structItem-startDate"><time class="u-dt" datetime="2026-12-15T20:43:06+0100"></time></div>
          </div>
          <div class="structItem structItem--thread">
            <div class="structItem-title">
              <a href="/thema/synthetic-show-s01e01.102/unread">Synthetic Show S01E01 German 1080p WEB H 264 - GRP</a>
            </div>
            <div class="structItem-startDate"><time class="u-dt" datetime="2026-12-15T21:00:00+0100"></time></div>
          </div>
        </div>
        """

        with (
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                return_value=FakeResponse(listing_html),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                side_effect=lambda _s, title, url, *_rest: f"dl://{title}|{url}",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            movie_releases = SearchSource().feed(state, time.time(), SEARCH_CAT_MOVIES)
            show_releases = SearchSource().feed(state, time.time(), SEARCH_CAT_SHOWS)

        self.assertEqual(1, len(movie_releases))
        self.assertEqual(
            "Synthetic.Movie.2026.German.DL.2160p.WEB-DL.DDP5.1.H265-GRP",
            movie_releases[0]["details"]["title"],
        )
        self.assertEqual(
            "https://bx.invalid/thema/synthetic-movie-2026.101/",
            movie_releases[0]["details"]["source"],
        )

        self.assertEqual(1, len(show_releases))
        self.assertEqual(
            "Synthetic.Show.S01E01.German.1080p.WEB.H264-GRP",
            show_releases[0]["details"]["title"],
        )
        self.assertEqual(
            "https://bx.invalid/thema/synthetic-show-s01e01.102/",
            show_releases[0]["details"]["source"],
        )

    def test_search_uses_post_type_strips_inline_labels_filters_nodes_and_paginates(
        self,
    ):
        state = make_shared_state()
        page1_html = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-quest-2026.201/">
                <span class="label label--royalBlue">2160p</span><span class="label-append">&nbsp;</span>Synthetic Quest 2026 German DL 2160p UHD BluRay x265 - GRP
              </a>
            </h3>
            <div class="contentRow-minor">
              <time class="u-dt" datetime="2026-12-20T12:00:00+0100"></time>
              <a href="/forum/4k-uhd.156/">4K/UHD</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-quest-request.202/">
                <span class="label">Suche</span><span class="label-append">&nbsp;</span>Synthetic Quest 2026 German 1080p BluRay x264 - GRP
              </a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/suche-video.154/">Suche Video</a>
            </div>
          </li>
        </ol>
        <a class="pageNav-jump--next" href="/search/999/?page=2&amp;q=Synthetic+Quest&amp;t=post">Next</a>
        """
        page2_html = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-quest-1080p.203/latest">
                <span class="label">1080p</span><span class="label-append">&nbsp;</span>Synthetic Quest 2026 German DL 1080p WEB - DL H 264 - GRP
              </a>
            </h3>
            <div class="contentRow-minor">
              <time class="u-dt" datetime="2026-12-19T12:00:00+0100"></time>
              <a href="/forum/hd-area.146/">HD Area</a>
            </div>
          </li>
        </ol>
        """
        calls = []

        def fake_fetch(_state, method, target_url, get_params=None, **_kwargs):
            calls.append((method, target_url, get_params))
            if len(calls) == 1:
                return FakeResponse(page1_html)
            return FakeResponse(page2_html)

        with (
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                side_effect=fake_fetch,
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                return_value="dl://ok",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            releases = SearchSource().search(
                state, time.time(), SEARCH_CAT_MOVIES, "Synthetic Quest"
            )

        self.assertEqual(2, len(calls))
        first_params = calls[0][2]
        self.assertIn(("search_type", "post"), first_params)
        self.assertIn(("c[title_only]", "1"), first_params)
        sent_nodes = tuple(int(v) for k, v in first_params if k == "c[nodes][]")
        self.assertEqual(MOVIE_NODES, sent_nodes)
        self.assertEqual(
            "https://bx.invalid/search/999/?page=2&q=Synthetic+Quest&t=post",
            calls[1][1],
        )

        self.assertEqual(
            [
                "Synthetic.Quest.2026.German.DL.2160p.UHD.BluRay.x265-GRP",
                "Synthetic.Quest.2026.German.DL.1080p.WEB-DL.H264-GRP",
            ],
            [r["details"]["title"] for r in releases],
        )
        self.assertEqual(
            "https://bx.invalid/thema/synthetic-quest-1080p.203/",
            releases[1]["details"]["source"],
        )

    def test_imdb_movie_search_falls_back_to_bare_title_when_year_query_is_empty(self):
        state = make_shared_state()
        queries = []
        hit_html = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetischer-film.301/">Synthetischer Film German 1080p BluRay x264 - GRP</a>
            </h3>
            <div class="contentRow-minor"><a href="/forum/hd-area.146/">HD Area</a></div>
          </li>
        </ol>
        """

        def fake_fetch(
            _state, method=None, target_url=None, get_params=None, **_kwargs
        ):
            _ = (method, target_url)
            kw = dict(get_params or []).get("keywords")
            queries.append(kw)
            if kw == "Synthetischer Film 2026":
                return FakeResponse("<ol class='block-body'></ol>")
            return FakeResponse(hit_html)

        with (
            patch(
                "quasarr.search.sources.templates.bx.search.get_localized_title",
                return_value="Synthetischer Film",
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.get_year",
                return_value=2026,
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                side_effect=fake_fetch,
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                return_value="dl://imdb",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            releases = SearchSource().search(
                state, time.time(), SEARCH_CAT_MOVIES, "tt1234567"
            )

        self.assertEqual(["Synthetischer Film 2026", "Synthetischer Film"], queries)
        self.assertEqual(1, len(releases))
        self.assertEqual("tt1234567", releases[0]["details"]["imdb_id"])

    def test_audio_search_queries_audio_nodes_and_preserves_spaced_titles(self):
        state = make_shared_state()
        audio_html = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-author-book-5.401/">
                <span class="label">Hörbuch</span><span class="label-append">&nbsp;</span>Synthetic Author - Synthetic Chronicle 05 - Unabridged (2026) MP3
              </a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/h%C3%B6rb%C3%BCcher-und-h%C3%B6rspiele.140/">Hörbücher</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-author-request.402/">Synthetic Author - Synthetic Chronicle 05</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/suche-h%C3%B6rbuch.142/">Suche Hörbuch</a>
            </div>
          </li>
        </ol>
        """
        captured_params = []

        def fake_fetch(
            _state, method=None, target_url=None, get_params=None, **_kwargs
        ):
            _ = (method, target_url)
            captured_params.extend(get_params or [])
            return FakeResponse(audio_html)

        with (
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                side_effect=fake_fetch,
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                return_value="dl://audio",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            releases = SearchSource().search(
                state,
                time.time(),
                SEARCH_CAT_MUSIC,
                "Synthetic Author Synthetic Chronicle",
            )

        sent_nodes = tuple(int(v) for k, v in captured_params if k == "c[nodes][]")
        self.assertEqual(AUDIO_NODES, sent_nodes)
        self.assertEqual(1, len(releases))
        self.assertEqual(
            "Synthetic Author - Synthetic Chronicle 05 - Unabridged (2026) MP3",
            releases[0]["details"]["title"],
        )


class BxDownloadTests(unittest.TestCase):
    def test_extracts_spoiler_crypter_links_and_compact_pass_colon_password(self):
        state = make_shared_state()
        thread_html = """
        <article class="message--post" id="js-post-1001">
          <div class="bbWrapper">
            <div>Pass:syntheticpw</div>
            <div class="bbCodeSpoiler">
              <div class="bbCodeSpoiler-content">
                <b>Hoster: ddownload.com</b>
                <a href="https://filecrypt.cc/Container/ABCDEF1234.html">Download</a>
                <img src="https://filecrypt.cc/Stat/ABCDEF1234.png">
              </div>
            </div>
          </div>
        </article>
        """

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(thread_html),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.check_links_online_status",
                side_effect=lambda links, _s: [[item[0], item[1]] for item in links],
            ) as check_online,
        ):
            result = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-book.401/",
                ["ddownload"],
                "Synthetic Book",
                "",
            )

        check_online.assert_called_once()
        self.assertEqual("syntheticpw", result["password"])
        self.assertEqual(
            [["https://filecrypt.cc/Container/ABCDEF1234.html", "ddownload"]],
            result["links"],
        )

    def test_extracts_glued_direct_hoster_links_and_filters_requested_mirrors(self):
        state = make_shared_state()
        glued = (
            "https://unsupported.invalid/file1.html"
            "https://rg.to/file/111111111111/part1.rar"
            "https://katfile.com/222222222222"
            "https://ddownload.com/333333333333"
        )
        thread_html = f"""
        <article class="message--post">
          <div class="bbWrapper">
            <p>Pass:compactkey</p>
            <p>{glued}</p>
          </div>
        </article>
        """

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(thread_html),
            ),
        ):
            result = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-glued.402/",
                ["ddownload", "rapidgator"],
                "Synthetic Glued",
                "",
            )

        self.assertEqual("compactkey", result["password"])
        self.assertEqual(
            [
                ["https://rg.to/file/111111111111/part1.rar", "rapidgator"],
                ["https://ddownload.com/333333333333", "ddownload"],
            ],
            result["links"],
        )

    def test_password_extraction_variants(self):
        repeated = BeautifulSoup(
            "<div>Archivpasswort: alpha77 - Passwort: alpha77</div>", "html.parser"
        )
        self.assertEqual("alpha77", _extract_password_from_post(repeated))

        not_needed = BeautifulSoup(
            "<div>Passwort: - wird nicht ben\u00f6tigt -</div>", "html.parser"
        )
        self.assertEqual("", _extract_password_from_post(not_needed))

        explicit_none = BeautifulSoup(
            "<div>Archiv-Passwort: Kein Passwort</div>", "html.parser"
        )
        self.assertEqual("", _extract_password_from_post(explicit_none))

        omitted = BeautifulSoup("<div>Hoster: DDL, RG | Parts: 3</div>", "html.parser")
        self.assertEqual("", _extract_password_from_post(omitted))


if __name__ == "__main__":
    unittest.main()
