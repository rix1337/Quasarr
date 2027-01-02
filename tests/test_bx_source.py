# -*- coding: utf-8 -*-

import logging
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from loguru import logger

from quasarr.constants import (
    SEARCH_CAT_BOOKS,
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
    _detect_direct_hoster,
    _extract_password_from_post,
    _extract_password_info_from_post,
    _meaningful_url_filename,
    _normalize_mirror_name,
)
from quasarr.search.sources.templates.bx.search import (
    AUDIO_NODES,
    BOOK_NODES,
    MOVIE_NODES,
    _expand_jahresthema_thread_releases,
    _is_multi_publication_pdf_bundle,
    _post_contains_supported_download,
    _releases_from_jahresthema_post,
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


@contextmanager
def _capture_bx_warnings():
    bx_logger = logging.getLogger("quasarr.bx.test")

    def _sink(message):
        record = message.record
        if record["level"].no >= 30:
            bx_logger.log(record["level"].no, "%s", record["message"])

    handler_id = logger.add(_sink, level="WARN")
    try:
        yield bx_logger
    finally:
        logger.remove(handler_id)


class BxTemplateRegistryTests(unittest.TestCase):
    def test_bx_is_registered_as_login_required_bundled_template(self):
        all_templates = templates.get_templates()
        self.assertIn("bx", all_templates)
        bx = all_templates["bx"]
        self.assertEqual("de", bx.language)
        self.assertTrue(bx.requires_login)
        self.assertTrue(bx.requires_account)
        self.assertFalse(bx.requires_browser_solver)
        self.assertEqual([2000, 3000, 5000, 7000], bx.supported_categories)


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

    def test_search_continues_past_zero_accepted_results_page_to_later_valid_page(self):
        state = make_shared_state()
        filtered_page1 = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/unrelated-discussion.210/">Synthetic Signal Talk without codec</a>
            </h3>
            <div class="contentRow-minor"><a href="/forum/filme.144/">Filme</a></div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-signal-show.211/">Synthetic Signal S01E01 German 1080p WEB H264 - GRP</a>
            </h3>
            <div class="contentRow-minor"><a href="/forum/animationsfilm-zeichentrick.148/">Anim</a></div>
          </li>
        </ol>
        <a class="pageNav-jump--next" href="/search/888/?page=2&amp;q=Synthetic+Signal&amp;t=post">Next</a>
        """
        valid_page2 = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/synthetic-signal-2026.212/">Synthetic Signal 2026 German DL 1080p BluRay x264 - GRP</a>
            </h3>
            <div class="contentRow-minor"><a href="/forum/hd-area.146/">HD Area</a></div>
          </li>
        </ol>
        """
        visited = []

        def fake_fetch(_state, method=None, target_url=None, get_params=None, **_kw):
            _ = (method, get_params)
            visited.append(target_url)
            if len(visited) == 1:
                return FakeResponse(filtered_page1)
            return FakeResponse(valid_page2)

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
                return_value="dl://p2",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            releases = SearchSource().search(
                state, time.time(), SEARCH_CAT_MOVIES, "Synthetic Signal"
            )

        self.assertEqual(2, len(visited))
        self.assertEqual(1, len(releases))
        self.assertEqual(
            "Synthetic.Signal.2026.German.DL.1080p.BluRay.x264-GRP",
            releases[0]["details"]["title"],
        )

    def test_search_falls_back_to_reply_body_discovery_and_pins_reply_post(self):
        state = make_shared_state()
        reply_search_html = """
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/audiobook-collection.600/post-88">Audiobook Collection Thread</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/h%C3%B6rb%C3%BCcher-und-h%C3%B6rspiele.140/">Hörbücher</a>
            </div>
          </li>
        </ol>
        """
        reply_thread_page = """
        <html>
          <article class="message--post" id="js-post-87" data-content="post-87">
            <div class="bbWrapper"><b>Other Author - Other Work (2025) MP3</b></div>
          </article>
          <article class="message--post" id="js-post-88" data-content="post-88">
            <div class="bbWrapper">
              <b>Synthetic Author - Hidden Gem 03 (2026) MP3</b>
              <p>Größe: 240 MB | Pass:reply.pw!</p>
              <a href="https://filecrypt.cc/Container/ABCD999999.html">Download</a>
            </div>
            <time class="u-dt" datetime="2026-12-28T14:00:00+0100"></time>
          </article>
        </html>
        """

        def fake_fetch(_state, method=None, target_url=None, get_params=None, **_kw):
            _ = method
            params_list = list(get_params or [])
            if target_url.endswith("/search/search"):
                if ("c[title_only]", "1") in params_list:
                    return FakeResponse("<ol class='block-body'></ol>")
                return FakeResponse(reply_search_html)
            if target_url.endswith("/post-88"):
                return FakeResponse(
                    reply_thread_page,
                    url="https://bx.invalid/thema/audiobook-collection.600/page-4#post-88",
                )
            raise AssertionError(f"Unexpected URL: {target_url}")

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
                side_effect=lambda _s, t, u, *_r: f"dl://{t}|{u}",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            releases = SearchSource().search(
                state,
                time.time(),
                SEARCH_CAT_MUSIC,
                "Synthetic Author Hidden Gem",
            )

        self.assertEqual(1, len(releases))
        self.assertEqual(
            "Synthetic Author - Hidden Gem 03 (2026) MP3",
            releases[0]["details"]["title"],
        )
        self.assertEqual(
            "https://bx.invalid/thema/audiobook-collection.600/page-4#post-88",
            releases[0]["details"]["source"],
        )
        self.assertEqual(240 * 1024 * 1024, releases[0]["details"]["size"])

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


class BxMagazineJahresthemaTests(unittest.TestCase):
    def test_expands_current_year_jahresthema_last_five_pages_and_keeps_standalone_issue(
        self,
    ):
        state = make_shared_state()
        current_year = datetime.now().year
        previous_year = current_year - 1
        fetched_thread_urls = []
        captured_params = []

        search_html = f"""
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-nr-01-{current_year}.701/">Sample Magazine - Nr.01 {current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-jahresthema-{current_year}.702/">Sample Magazine - Jahresthema {current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-jahresthema-{previous_year}.703/">Sample Magazine - Jahresthema {previous_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
        </ol>
        """

        first_thread_page = """
        <html>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page pageNav-page--current"><a href="/thema/sample-magazine-jahresthema.702/">1</a></li>
              <li class="pageNav-page"><a href="/thema/sample-magazine-jahresthema.702/page-2">2</a></li>
              <li class="pageNav-page"><input class="js-pageJumpPage" type="number" max="7"></li>
            </ul>
          </nav>
        </html>
        """

        def thread_page(page_num):
            return f"""
            <html>
              <article class="message--post" id="js-post-70{page_num}" data-content="post-70{page_num}">
                <div class="bbWrapper">
                  <b>Sample Magazine No {page_num:02d} vom 1{page_num}. Januar {current_year}</b>
                  <p>German | 120 Pages | True-PDF | Retail | 18,4 MB</p>
                  <a href="https://ddownload.com/issue00{page_num}/Sample_Mag_{page_num}.pdf">Download</a>
                </div>
                <time class="u-dt" datetime="{current_year}-01-1{page_num}T10:00:00+0100"></time>
              </article>
            </html>
            """

        def fake_fetch(_state, method=None, target_url=None, get_params=None, **_kw):
            _ = method
            if target_url.endswith("/search/search"):
                captured_params.extend(get_params or [])
                return FakeResponse(search_html)
            fetched_thread_urls.append(target_url)
            if target_url.endswith(f"jahresthema-{current_year}.702/"):
                return FakeResponse(first_thread_page, url=target_url)
            for p in range(3, 8):
                if target_url.endswith(f"jahresthema-{current_year}.702/page-{p}"):
                    return FakeResponse(thread_page(p), url=target_url)
            raise AssertionError(f"Unexpected thread fetch: {target_url}")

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
                side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            releases = SearchSource().search(
                state, time.time(), SEARCH_CAT_BOOKS, "Sample Magazine"
            )

        sent_nodes = tuple(int(v) for k, v in captured_params if k == "c[nodes][]")
        self.assertEqual(BOOK_NODES, sent_nodes)

        titles = [r["details"]["title"] for r in releases]
        self.assertNotIn(f"Sample.Magazine-Jahresthema.{current_year}", titles)
        self.assertIn(f"Sample.Magazine-Nr.01.{current_year}", titles)
        self.assertIn(
            f"Sample.Magazine.No.03.vom.13.Januar.{current_year}",
            titles,
        )
        self.assertIn(
            f"Sample.Magazine.No.07.vom.17.Januar.{current_year}",
            titles,
        )
        self.assertEqual(
            [
                f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.702/",
                f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.702/page-3",
                f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.702/page-4",
                f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.702/page-5",
                f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.702/page-6",
                f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.702/page-7",
            ],
            fetched_thread_urls,
        )
        expanded = [
            r
            for r in releases
            if f"jahresthema-{current_year}.702" in r["details"]["source"]
        ]
        self.assertEqual(5, len(expanded))
        self.assertTrue(
            all(urlsplit(r["details"]["source"]).fragment for r in expanded)
        )
        self.assertEqual(18 * 1024 * 1024, expanded[0]["details"]["size"])

    def test_multi_issue_jahresthema_post_emits_all_issues_and_isolates_sibling_passwords(
        self,
    ):
        state = make_shared_state()
        current_year = datetime.now().year
        thread_url = (
            f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.705/"
        )
        post_html = f"""
        <html>
          <h1 class="p-title-value">Sample Magazine - Jahresthema {current_year}</h1>
          <article class="message--post" id="js-post-705" data-content="post-705">
            <div class="bbWrapper">
              <h3>Sample Magazine Nr. 01 {current_year}</h3>
              <p>German | True-PDF | Size: 12,0 MB | Passwort: pw.issue.01</p>
              <a href="https://ddownload.com/issue01file11">DDownload</a>

              <h3>Sample Magazine Nr. 02 {current_year}</h3>
              <p>German | True-PDF | Size: 18,4 MB | Passwort: pw.issue.02</p>
              <a href="https://ddownload.com/issue02file22">DDownload</a>

              <h3>Sample Magazine Nr. 03 {current_year}</h3>
              <p>German | True-PDF | Size: 22,0 MB | Passwort: pw.issue.03</p>
              <a href="https://ddownload.com/issue03file33">DDownload</a>
            </div>
            <time class="u-dt" datetime="{current_year}-01-15T10:00:00+0100"></time>
          </article>
        </html>
        """
        post_soup = BeautifulSoup(post_html, "html.parser").select_one(
            "article.message--post"
        )

        with patch(
            "quasarr.search.sources.templates.bx.search.generate_download_link",
            side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
        ):
            post_releases = _releases_from_jahresthema_post(
                state,
                "bx.invalid",
                post_soup,
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                default_year=current_year,
            )

        self.assertEqual(3, len(post_releases))
        self.assertEqual(
            [
                f"Sample.Magazine.Nr.01.{current_year}",
                f"Sample.Magazine.Nr.02.{current_year}",
                f"Sample.Magazine.Nr.03.{current_year}",
            ],
            [r["details"]["title"] for r in post_releases],
        )
        self.assertEqual(
            [12 * 1024 * 1024, 18 * 1024 * 1024, 22 * 1024 * 1024],
            [r["details"]["size"] for r in post_releases],
        )
        self.assertTrue(
            all(
                r["details"]["source"] == f"{thread_url}#post-705"
                for r in post_releases
            )
        )

        search_html = f"""
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-jahresthema-{current_year}.705/">Sample Magazine - Jahresthema {current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
        </ol>
        """

        def fake_search_fetch(_state, method=None, target_url=None, **_kw):
            _ = method
            if str(target_url).endswith("/search/search"):
                return FakeResponse(search_html)
            return FakeResponse(post_html, url=target_url)

        with (
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                side_effect=fake_search_fetch,
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            searched = SearchSource().search(
                state, time.time(), SEARCH_CAT_BOOKS, "Sample Magazine"
            )
            expanded = _expand_jahresthema_thread_releases(
                state,
                "bx.invalid",
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                thread_title=f"Sample Magazine - Jahresthema {current_year}",
            )

        self.assertEqual(3, len(searched))
        self.assertEqual(3, len(expanded))

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(post_html, url=f"{thread_url}#post-705"),
            ),
        ):
            dl_issue_2 = DownloadSource().get_download_links(
                state,
                f"{thread_url}#post-705",
                ["ddownload"],
                f"Sample.Magazine.Nr.02.{current_year}",
                "",
            )

        self.assertEqual(
            [["https://ddownload.com/issue02file22", "ddownload"]],
            dl_issue_2["links"],
        )
        self.assertEqual("pw.issue.02", dl_issue_2["password"])

        # Short headings ("Nr. 01" / "Nr. 02") rely on thread_title for publication tokens,
        # and section 02 without its own password must never inherit sibling section 01's password.
        short_heading_no_pw_html = f"""
        <html>
          <h1 class="p-title-value">Sample Magazine - Jahresthema {current_year}</h1>
          <article class="message--post" id="js-post-705" data-content="post-705">
            <div class="bbWrapper">
              <p>General Info outside sections</p>
              <b>Nr. 01</b>
              <p>Passwort: pw.issue.01</p>
              <a href="https://ddownload.com/issue01only">DDownload</a>

              <b>Nr. 02</b>
              <a href="https://ddownload.com/issue02only">DDownload</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(
                    short_heading_no_pw_html, url=f"{thread_url}#post-705"
                ),
            ),
        ):
            isolated = DownloadSource().get_download_links(
                state,
                f"{thread_url}#post-705",
                ["ddownload"],
                f"Sample.Magazine.Nr.02.{current_year}",
                "",
            )

        self.assertEqual(
            [["https://ddownload.com/issue02only", "ddownload"]],
            isolated["links"],
        )
        self.assertEqual("", isolated["password"])

        # Preamble password outside sibling sections IS eligible when section 02 has none.
        preamble_pw_html = f"""
        <html>
          <h1 class="p-title-value">Sample Magazine - Jahresthema {current_year}</h1>
          <article class="message--post" id="js-post-705" data-content="post-705">
            <div class="bbWrapper">
              <p>Passwort: shared.preamble.pw</p>
              <b>Nr. 01</b>
              <p>Passwort: pw.issue.01</p>
              <a href="https://ddownload.com/issue01only">DDownload</a>

              <b>Nr. 02</b>
              <a href="https://ddownload.com/issue02only">DDownload</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(
                    preamble_pw_html, url=f"{thread_url}#post-705"
                ),
            ),
        ):
            with_preamble = DownloadSource().get_download_links(
                state,
                f"{thread_url}#post-705",
                ["ddownload"],
                f"Sample.Magazine.Nr.02.{current_year}",
                "",
            )
        self.assertEqual("shared.preamble.pw", with_preamble["password"])

    def test_rejects_daily_bundles_and_multipacks_in_search_and_feed(self):
        state = make_shared_state()
        current_year = datetime.now().year

        # 1. Multi-publication post sharing one common container is a bundle, not a single issue.
        multi_pub_bundle_post = BeautifulSoup(
            f"""
            <article class="message--post" id="js-post-710" data-content="post-710">
              <div class="bbWrapper">
                <b>Other Paper Nr. 01 {current_year}</b><br>
                <b>Third Mag Nr. 02 {current_year}</b><br>
                <b>Fourth Daily Nr. 03 {current_year}</b><br>
                <p>Size: 915 MB</p>
                <a href="https://filecrypt.cc/Container/BUNDLE9999.html">Download</a>
              </div>
              <time class="u-dt" datetime="{current_year}-01-01T10:00:00+0100"></time>
            </article>
            """,
            "html.parser",
        ).select_one("article.message--post")

        daily_bundle_post = BeautifulSoup(
            f"""
            <article class="message--post" id="js-post-711" data-content="post-711">
              <div class="bbWrapper">
                <b>Tagespresse Paket 01.01.{current_year}</b>
                <p>Size: 915 MB</p>
                <a href="https://filecrypt.cc/Container/DAILY9999.html">Download</a>
              </div>
              <time class="u-dt" datetime="{current_year}-01-01T10:00:00+0100"></time>
            </article>
            """,
            "html.parser",
        ).select_one("article.message--post")

        with patch(
            "quasarr.search.sources.templates.bx.search.generate_download_link",
            side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
        ):
            self.assertEqual(
                [],
                _releases_from_jahresthema_post(
                    state,
                    "bx.invalid",
                    multi_pub_bundle_post,
                    f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.710/",
                    "Sample Magazine",
                    None,
                    "bx",
                    SEARCH_CAT_BOOKS,
                    default_year=current_year,
                ),
            )
            self.assertEqual(
                [],
                _releases_from_jahresthema_post(
                    state,
                    "bx.invalid",
                    daily_bundle_post,
                    f"https://bx.invalid/thema/tagespresse-jahresthema-{current_year}.711/",
                    "Tagespresse",
                    None,
                    "bx",
                    SEARCH_CAT_BOOKS,
                    default_year=current_year,
                ),
            )

        # 2. Standalone SEARCH_CAT_BOOKS feed() and search() reject bundle/multipack items.
        feed_html = f"""
        <div class="structItemContainer">
          <div class="structItem structItem--thread">
            <div class="structItem-title">
              <a href="/thema/tagespresse-paket.{720}/">Tagespresse Paket 01.01.{current_year}</a>
            </div>
            <div class="structItem-startDate"><time class="u-dt" datetime="{current_year}-01-01T10:00:00+0100"></time></div>
          </div>
          <div class="structItem structItem--thread">
            <div class="structItem-title">
              <a href="/thema/zeitschriften-multipack.{721}/">Zeitschriften Multipack {current_year}</a>
            </div>
            <div class="structItem-startDate"><time class="u-dt" datetime="{current_year}-01-01T10:05:00+0100"></time></div>
          </div>
          <div class="structItem structItem--thread">
            <div class="structItem-title">
              <a href="/thema/magazin-konvolut.{722}/">Magazin Konvolut Diverse {current_year}</a>
            </div>
            <div class="structItem-startDate"><time class="u-dt" datetime="{current_year}-01-01T10:10:00+0100"></time></div>
          </div>
          <div class="structItem structItem--thread">
            <div class="structItem-title">
              <a href="/thema/sample-magazine-nr-04.{723}/">Sample Magazine Nr.04 {current_year}</a>
            </div>
            <div class="structItem-startDate"><time class="u-dt" datetime="{current_year}-01-01T10:15:00+0100"></time></div>
          </div>
        </div>
        """

        search_html = f"""
        <ol class="block-body">
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-paket.{724}/">Sample Magazine Paket 01.01.{current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-multipack.{725}/">Sample Magazine Multipack {current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-bundle.{726}/">Sample Magazine Bundle {current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
          <li class="block-row">
            <h3 class="contentRow-title">
              <a href="/thema/sample-magazine-nr-04.{723}/">Sample Magazine Nr.04 {current_year}</a>
            </h3>
            <div class="contentRow-minor">
              <a href="/forum/magazine-und-zeitschriften.130/">Magazine</a>
            </div>
          </li>
        </ol>
        """

        with (
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                side_effect=lambda _s, method=None, target_url=None, **_k: (
                    FakeResponse(search_html)
                    if str(target_url).endswith("/search/search")
                    else FakeResponse(feed_html)
                ),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
            ),
            patch("quasarr.search.sources.templates.bx.search.clear_hostname_issue"),
        ):
            feed_releases = SearchSource().feed(state, time.time(), SEARCH_CAT_BOOKS)
            search_releases = SearchSource().search(
                state, time.time(), SEARCH_CAT_BOOKS, "Sample Magazine"
            )
            explicit_paket_releases = SearchSource().search(
                state, time.time(), SEARCH_CAT_BOOKS, "Sample Magazine Paket"
            )

        self.assertEqual(
            [f"Sample.Magazine.Nr.04.{current_year}"],
            [r["details"]["title"] for r in feed_releases],
        )
        self.assertEqual(
            [f"Sample.Magazine.Nr.04.{current_year}"],
            [r["details"]["title"] for r in search_releases],
        )
        self.assertIn(
            f"Sample.Magazine.Paket.01.01.{current_year}",
            [r["details"]["title"] for r in explicit_paket_releases],
        )

    def test_plaintext_multi_issue_and_short_bold_headings_and_38_pdf_bundles(self):
        state = make_shared_state()
        current_year = datetime.now().year
        thread_url = (
            f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.730/"
        )

        # 1. Plain-text <br>-separated 3-issue magazine post (no <b>/<h3> headings).
        plaintext_post_html = f"""
        <html>
          <h1 class="p-title-value">Sample Magazine - Jahresthema {current_year}</h1>
          <article class="message--post" id="js-post-730" data-content="post-730">
            <div class="bbWrapper">
              Sample Magazine Nr. 01 {current_year}<br>
              Size: 10 MB | Passwort: pw.plain.01<br>
              https://ddownload.com/plain01<br><br>
              Sample Magazine Nr. 02 {current_year}<br>
              Size: 15 MB | Passwort: pw.plain.02<br>
              https://ddownload.com/plain02<br><br>
              Sample Magazine Nr. 03 {current_year}<br>
              Size: 20 MB | Passwort: pw.plain.03<br>
              https://ddownload.com/plain03
            </div>
            <time class="u-dt" datetime="{current_year}-02-01T10:00:00+0100"></time>
          </article>
        </html>
        """
        plaintext_post = BeautifulSoup(plaintext_post_html, "html.parser").select_one(
            "article.message--post"
        )
        with patch(
            "quasarr.search.sources.templates.bx.search.generate_download_link",
            side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
        ):
            plain_releases = _releases_from_jahresthema_post(
                state,
                "bx.invalid",
                plaintext_post,
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                default_year=current_year,
            )

        self.assertEqual(
            [
                f"Sample.Magazine.Nr.01.{current_year}",
                f"Sample.Magazine.Nr.02.{current_year}",
                f"Sample.Magazine.Nr.03.{current_year}",
            ],
            [r["details"]["title"] for r in plain_releases],
        )
        self.assertEqual(
            [10 * 1024 * 1024, 15 * 1024 * 1024, 20 * 1024 * 1024],
            [r["details"]["size"] for r in plain_releases],
        )

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(
                    plaintext_post_html, url=f"{thread_url}#post-730"
                ),
            ),
        ):
            plain_dl = DownloadSource().get_download_links(
                state,
                f"{thread_url}#post-730",
                ["ddownload"],
                f"Sample.Magazine.Nr.02.{current_year}",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/plain02", "ddownload"]], plain_dl["links"]
        )
        self.assertEqual("pw.plain.02", plain_dl["password"])

        # 2. Short <b>Nr. 01</b> .. <b>Nr. 03</b> headings emit all 3 issues in search.py and isolate Nr. 02 in download.py.
        short_bold_html = f"""
        <html>
          <h1 class="p-title-value">Sample Magazine - Jahresthema {current_year}</h1>
          <article class="message--post" id="js-post-731" data-content="post-731">
            <div class="bbWrapper">
              <b>Nr. 01</b>
              <p>Size: 11 MB | Passwort: pw.short.01</p>
              <a href="https://ddownload.com/short01">Download</a>
              <b>Nr. 02</b>
              <p>Size: 14 MB | Passwort: pw.short.02</p>
              <a href="https://ddownload.com/short02">Download</a>
              <b>Nr. 03</b>
              <p>Size: 17 MB | Passwort: pw.short.03</p>
              <a href="https://ddownload.com/short03">Download</a>
            </div>
            <time class="u-dt" datetime="{current_year}-02-02T10:00:00+0100"></time>
          </article>
        </html>
        """
        short_bold_post = BeautifulSoup(short_bold_html, "html.parser").select_one(
            "article.message--post"
        )
        with (
            patch(
                "quasarr.search.sources.templates.bx.search.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.fetch_via_requests_session",
                return_value=FakeResponse(short_bold_html, url=thread_url),
            ),
            patch(
                "quasarr.search.sources.templates.bx.search.generate_download_link",
                side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
            ),
        ):
            short_post_releases = _releases_from_jahresthema_post(
                state,
                "bx.invalid",
                short_bold_post,
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                default_year=current_year,
            )
            short_expanded = _expand_jahresthema_thread_releases(
                state,
                "bx.invalid",
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                thread_title=f"Sample Magazine - Jahresthema {current_year}",
            )

        self.assertEqual(
            [
                f"Sample.Magazine.Nr.01.{current_year}",
                f"Sample.Magazine.Nr.02.{current_year}",
                f"Sample.Magazine.Nr.03.{current_year}",
            ],
            [r["details"]["title"] for r in short_post_releases],
        )
        self.assertEqual(3, len(short_expanded))

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(
                    short_bold_html, url=f"{thread_url}#post-731"
                ),
            ),
        ):
            short_dl = DownloadSource().get_download_links(
                state,
                f"{thread_url}#post-731",
                ["ddownload"],
                f"Sample.Magazine.Nr.02.{current_year}",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/short02", "ddownload"]], short_dl["links"]
        )
        self.assertEqual("pw.short.02", short_dl["password"])

        # 3. Multi-publication bundle variants (date-only foreign <b>, mixed <b>+plain foreign, and 38-PDF shared container) are rejected.
        date_only_foreign_html = f"""
        <article class="message--post" id="js-post-732" data-content="post-732">
          <div class="bbWrapper">
            <b>Other Paper - 01.01.{current_year}</b><br>
            <b>Third Daily - 01.01.{current_year}</b><br>
            <p>Size: 410 MB</p>
            <a href="https://filecrypt.cc/Container/FOREIGNDATE.html">Download</a>
          </div>
          <time class="u-dt" datetime="{current_year}-01-01T10:00:00+0100"></time>
        </article>
        """
        mixed_foreign_html = f"""
        <article class="message--post" id="js-post-733" data-content="post-733">
          <div class="bbWrapper">
            <b>Other Paper Nr. 01 {current_year}</b><br>
            Third Daily Nr. 02 {current_year}<br>
            Fourth Mag Nr. 03 {current_year}<br>
            <p>Size: 520 MB</p>
            <a href="https://filecrypt.cc/Container/MIXEDFOREIGN.html">Download</a>
          </div>
          <time class="u-dt" datetime="{current_year}-01-01T10:00:00+0100"></time>
        </article>
        """
        pdf_links_38 = "<br>".join(
            f'<a href="https://ddownload.com/pdf{idx:02d}/Pub_{idx:02d}_01_01_{current_year}.pdf">Pub_{idx:02d}.pdf</a>'
            for idx in range(1, 39)
        )
        bundle_38_pdfs_html = f"""
        <article class="message--post" id="js-post-734" data-content="post-734">
          <div class="bbWrapper">
            <b>Sample Magazine 01.01.{current_year}</b>
            <p>Size: 915 MB</p>
            {pdf_links_38}
          </div>
          <time class="u-dt" datetime="{current_year}-01-01T10:00:00+0100"></time>
        </article>
        """
        for label, bundle_html in (
            ("date_only_foreign", date_only_foreign_html),
            ("mixed_foreign", mixed_foreign_html),
            ("38_pdfs_shared", bundle_38_pdfs_html),
        ):
            with self.subTest(label=label):
                bundle_post = BeautifulSoup(bundle_html, "html.parser").select_one(
                    "article.message--post"
                )
                with patch(
                    "quasarr.search.sources.templates.bx.search.generate_download_link",
                    side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
                ):
                    self.assertEqual(
                        [],
                        _releases_from_jahresthema_post(
                            state,
                            "bx.invalid",
                            bundle_post,
                            thread_url,
                            "Sample Magazine",
                            None,
                            "bx",
                            SEARCH_CAT_BOOKS,
                            default_year=current_year,
                        ),
                    )

    def test_same_magazine_multi_supplement_pdfs_are_not_rejected_as_bundle(self):
        state = make_shared_state()
        current_year = datetime.now().year
        thread_url = (
            f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.735/"
        )
        supplement_post = BeautifulSoup(
            f"""
            <article class="message--post" id="js-post-735" data-content="post-735">
              <div class="bbWrapper">
                <h3>Sample Magazine Januar {current_year}</h3>
                <p>Size: 45 MB</p>
                <a href="https://ddownload.com/s1/Sample_Magazine_Sonderheft_01_{current_year}.pdf">Sonderheft 01</a><br>
                <a href="https://ddownload.com/s2/Sample_Magazine_Ausgabe_02_{current_year}.pdf">Ausgabe 02</a><br>
                <a href="https://ddownload.com/s3/Sample_Magazine_Extra_03_{current_year}.pdf">Extra 03</a>
              </div>
              <time class="u-dt" datetime="{current_year}-01-10T10:00:00+0100"></time>
            </article>
            """,
            "html.parser",
        ).select_one("article.message--post")

        with patch(
            "quasarr.search.sources.templates.bx.search.generate_download_link",
            side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
        ):
            releases = _releases_from_jahresthema_post(
                state,
                "bx.invalid",
                supplement_post,
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                default_year=current_year,
            )

        self.assertEqual(1, len(releases))
        self.assertEqual(
            f"Sample.Magazine.Januar.{current_year}",
            releases[0]["details"]["title"],
        )
        self.assertEqual(f"{thread_url}#post-735", releases[0]["details"]["source"])

    def test_malformed_ipv6_bracket_urls_do_not_crash_search_helpers(self):
        state = make_shared_state()
        current_year = datetime.now().year
        thread_url = (
            f"https://bx.invalid/thema/sample-magazine-jahresthema-{current_year}.736/"
        )
        post = BeautifulSoup(
            f"""
            <article class="message--post" id="js-post-736" data-content="post-736">
              <div class="bbWrapper">
                <h3>Sample Magazine Nr. 01 {current_year}</h3>
                <p>Size: 16 MB</p>
                <p>Broken raw links: https://[bad]/issue.pdf https://hoster.invalid[bad]/issue.pdf https://[tag/issue.pdf</p>
                <a href="https://hoster.invalid/[tag]/issue.pdf">Bracket Path</a><br>
                <a href="https://[bad]/broken.pdf">Bad IPv6</a><br>
                <a href="https://ddownload.com/valid736/Sample_Magazine_Nr_01.pdf">Download</a>
              </div>
              <time class="u-dt" datetime="{current_year}-01-12T10:00:00+0100"></time>
            </article>
            """,
            "html.parser",
        ).select_one("article.message--post")

        self.assertFalse(_is_multi_publication_pdf_bundle(post, "Sample Magazine"))
        self.assertTrue(_post_contains_supported_download(post))

        with patch(
            "quasarr.search.sources.templates.bx.search.generate_download_link",
            side_effect=lambda _s, title, url, *_r: f"dl://{title}|{url}",
        ):
            releases = _releases_from_jahresthema_post(
                state,
                "bx.invalid",
                post,
                thread_url,
                "Sample Magazine",
                None,
                "bx",
                SEARCH_CAT_BOOKS,
                default_year=current_year,
            )

        self.assertEqual(1, len(releases))
        self.assertEqual(
            f"Sample.Magazine.Nr.01.{current_year}",
            releases[0]["details"]["title"],
        )
        self.assertEqual(f"{thread_url}#post-736", releases[0]["details"]["source"])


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

    def test_extracts_glued_direct_hoster_links_and_ignores_affiliate_or_folder_urls(
        self,
    ):
        state = make_shared_state()
        glued = (
            "https://unsupported.invalid/file1.html"
            "https://ddownload.com/free3897.html"
            "https://nitroflare.com/folder/467/archive"
            "https://rg.to/file/111111111111/part1.rar"
            "https://katfile.com/222222222222"
            "https://ddownload.com/333333333333"
        )
        thread_html = f"""
        <article class="message--post">
          <div class="bbWrapper">
            <p>Pass:compact.key!</p>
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

        self.assertEqual("compact.key!", result["password"])
        self.assertEqual(
            [
                ["https://rg.to/file/111111111111/part1.rar", "rapidgator"],
                ["https://ddownload.com/333333333333", "ddownload"],
            ],
            result["links"],
        )

    def test_reupload_quoting_kein_passwort_keeps_own_password_and_trailing_punctuation(
        self,
    ):
        quoted_reupload = BeautifulSoup(
            """
            <article class="message--post" id="js-post-55">
              <div class="bbWrapper">
                <blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="OriginalUploader" data-source="post: 10">
                  <div class="bbCodeBlock-title">OriginalUploader schrieb:</div>
                  <div class="bbCodeBlock-content">
                    Archiv-Passwort: Kein Passwort
                    <a href="https://rg.to/file/dead000000/old.rar">Dead</a>
                  </div>
                </blockquote>
                <p>Reupload online!</p>
                <p>Hoster: Rapidgator | Parts: 2 | Passwort: reup.exact,pw;!</p>
                <a href="https://rg.to/file/live999999/new.rar">Mirror</a>
              </div>
            </article>
            """,
            "html.parser",
        ).select_one("article.message--post")

        self.assertEqual(
            "reup.exact,pw;!", _extract_password_from_post(quoted_reupload)
        )

        bare_quote_reupload = BeautifulSoup(
            """
            <article class="message--post">
              <div class="bbWrapper">
                <blockquote>Passwort: - wird nicht ben\u00f6tigt -</blockquote>
                <div>Pass:literal.dot.</div>
              </div>
            </article>
            """,
            "html.parser",
        ).select_one("article.message--post")
        self.assertEqual(
            "literal.dot.", _extract_password_from_post(bare_quote_reupload)
        )

    def test_password_extraction_handles_spoiler_buttons_decorative_boxes_and_no_password(
        self,
    ):
        spoiler_pw = BeautifulSoup(
            """
            <div class="bbWrapper">
              Passwort:
              <div class="bbCodeSpoiler">
                <button class="bbCodeSpoiler-button"><span>Spoiler</span><span>Mehr ansehen</span></button>
                <div class="bbCodeSpoiler-content">Hidden.Pass;1</div>
              </div>
            </div>
            """,
            "html.parser",
        )
        self.assertEqual("Hidden.Pass;1", _extract_password_from_post(spoiler_pw))

        decorative_box = BeautifulSoup(
            """
            <div class="bbWrapper">
              <blockquote class="bbCodeBlock bbCodeBlock--quote">
                <div class="bbCodeBlock-content">Archivpasswort: alpha77. - Passwort: alpha77.</div>
              </blockquote>
            </div>
            """,
            "html.parser",
        )
        self.assertEqual("alpha77.", _extract_password_from_post(decorative_box))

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

    def test_unpinned_multipage_thread_walks_to_later_page_for_working_reupload(self):
        state = make_shared_state()
        page1_html = """
        <html>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page"><a href="/thema/synthetic-reup.800/">1</a></li>
              <li class="pageNav-page"><a href="/thema/synthetic-reup.800/page-3">3</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <p>Passwort: old.dead.pw</p>
              <b>Rapidgator</b>
              <a href="https://filecrypt.cc/Container/DEAD000001.html">Download</a>
              <img src="https://filecrypt.cc/Stat/DEAD000001.png">
            </div>
          </article>
        </html>
        """
        page3_html = """
        <html>
          <article class="message--post" id="js-post-44" data-content="post-44">
            <div class="bbWrapper"><p>Down, please reupload!</p></div>
          </article>
          <article class="message--post" id="js-post-45" data-content="post-45">
            <div class="bbWrapper">
              <blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="OP">
                <div class="bbCodeBlock-title">OP schrieb:</div>
                <div class="bbCodeBlock-content">Passwort: Kein Passwort</div>
              </blockquote>
              <p>Fresh reupload!</p>
              <p>Passwort: fresh.reply.pw!</p>
              <b>DDownload</b>
              <a href="https://filecrypt.cc/Container/LIVE000045.html">Download</a>
              <img src="https://filecrypt.cc/Stat/LIVE000045.png">
            </div>
          </article>
        </html>
        """
        fetched_urls = []

        def fake_fetch(_state, method=None, target_url=None, **_kw):
            _ = method
            fetched_urls.append(target_url)
            if target_url.endswith("/page-3"):
                return FakeResponse(page3_html, url=target_url)
            return FakeResponse(page1_html, url=target_url)

        def fake_online_check(links_with_status, _s):
            return [
                [item[0], item[1]]
                for item in links_with_status
                if "LIVE000045" in item[0]
            ]

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                side_effect=fake_fetch,
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.check_links_online_status",
                side_effect=fake_online_check,
            ),
        ):
            result = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-reup.800/",
                ["ddownload", "rapidgator"],
                "Synthetic.Reup.2026",
                "",
            )

        self.assertEqual(
            [
                "https://bx.invalid/thema/synthetic-reup.800/",
                "https://bx.invalid/thema/synthetic-reup.800/page-3",
            ],
            fetched_urls,
        )
        self.assertEqual(
            [["https://filecrypt.cc/Container/LIVE000045.html", "ddownload"]],
            result["links"],
        )
        self.assertEqual("fresh.reply.pw!", result["password"])

        # Unverified direct-link reupload on page 2 also overrides stale OP direct link.
        direct_p1 = """
        <html>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page"><a href="/thema/synthetic-direct.802/">1</a></li>
              <li class="pageNav-page"><a href="/thema/synthetic-direct.802/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-1">
            <div class="bbWrapper">
              <p>Passwort: stale.op.pw</p>
              <a href="https://ddownload.com/stale00001">Dead OP</a>
            </div>
          </article>
        </html>
        """
        direct_p2 = """
        <html>
          <article class="message--post" id="js-post-22">
            <div class="bbWrapper">
              <p>Passwort: newer.direct.pw!</p>
              <a href="https://ddownload.com/fresh00022">Reupload</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                side_effect=lambda _s, method=None, target_url=None, **_k: (
                    FakeResponse(direct_p2, url=target_url)
                    if str(target_url).endswith("/page-2")
                    else FakeResponse(direct_p1, url=target_url)
                ),
            ),
        ):
            direct_res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-direct.802/",
                ["ddownload"],
                "Synthetic.Direct.2026",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/fresh00022", "ddownload"]],
            direct_res["links"],
        )
        self.assertEqual("newer.direct.pw!", direct_res["password"])

    def test_targeted_reply_by_fragment_or_post_path_uses_only_target_post(self):
        state = make_shared_state()
        multi_post_page = """
        <html>
          <article class="message--post" id="js-post-41" data-content="post-41">
            <div class="bbWrapper">
              <p>Passwort: wrong.first.pw</p>
              <a href="https://ddownload.com/wrong41">Download</a>
            </div>
          </article>
          <article class="message--post" id="js-post-42" data-content="post-42">
            <div class="bbWrapper">
              <p>Passwort: exact.target.pw.</p>
              <a href="https://ddownload.com/right42">Download</a>
            </div>
          </article>
        </html>
        """

        for target_url in (
            "https://bx.invalid/thema/synthetic-multi.801/page-3#post-42",
            "https://bx.invalid/thema/synthetic-multi.801/post-42",
        ):
            with (
                self.subTest(target_url=target_url),
                patch(
                    "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                    return_value=MagicMock(),
                ),
                patch(
                    "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                    return_value=FakeResponse(multi_post_page, url=target_url),
                ),
            ):
                result = DownloadSource().get_download_links(
                    state,
                    target_url,
                    ["ddownload"],
                    "Synthetic Target",
                    "",
                )

            self.assertEqual(
                [["https://ddownload.com/right42", "ddownload"]],
                result["links"],
            )
            self.assertEqual("exact.target.pw.", result["password"])

        # Missing requested post fragment on a 1-page thread must not fall back to post-41.
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(multi_post_page),
            ),
        ):
            missing = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-multi.801/#post-999",
                ["ddownload"],
                "Synthetic Missing",
                "",
            )
        self.assertEqual([], missing["links"])
        self.assertEqual("", missing["password"])

    def test_passwordless_forms_return_explicit_none_and_empty_password(self):
        cases = (
            "<div>Passwort: Kein Passwort / wird nicht ben\u00f6tigt</div>",
            "<div>Passwort: nicht ben\u00f6tigt</div>",
            "<div>Passwort: nicht ben\u00f6tigt!</div>",
            "<div>Passwort: keins</div>",
            "<div>Passwort: keins.</div>",
            "<div>Kein Passwort vorhanden</div>",
            "<div>Ohne Passwort</div>",
            "<div>Passwort wird nicht ben\u00f6tigt</div>",
        )
        for html in cases:
            with self.subTest(html=html):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(
                    ("", "explicit_none"), _extract_password_info_from_post(soup)
                )
                self.assertEqual("", _extract_password_from_post(soup))

        state = make_shared_state()
        thread_html = """
        <article class="message--post" id="js-post-901">
          <div class="bbWrapper">
            <p>Passwort: Kein Passwort / wird nicht ben\u00f6tigt</p>
            <a href="https://ddownload.com/nopw901">Download</a>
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
                "https://bx.invalid/thema/synthetic-nopw.901/",
                ["ddownload"],
                "Synthetic NoPw",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/nopw901", "ddownload"]], result["links"]
        )
        self.assertEqual("", result["password"])

    def test_op_reference_phrases_and_op_password_inheritance(self):
        for html in (
            "<div>Passwort: siehe Startpost</div>",
            "<div>Passwort: siehe Startpost.</div>",
            "<div>Passwort ist im Startpost</div>",
            "<div>Passwort: wie im Startpost</div>",
        ):
            with self.subTest(html=html):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(("", "see_op"), _extract_password_info_from_post(soup))
                self.assertEqual("", _extract_password_from_post(soup))

        state = make_shared_state()
        base_url = "https://bx.invalid/thema/synthetic-op-inherit.820/"

        def make_op_page(op_pw_line, *, total_pages=2):
            return f"""
            <html>
              <nav class="pageNavWrapper">
                <ul class="pageNav-main">
                  <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-inherit.820/">1</a></li>
                  <li class="pageNav-page"><a href="/thema/synthetic-op-inherit.820/page-{total_pages}">{total_pages}</a></li>
                </ul>
              </nav>
              <article class="message--post" id="js-post-1" data-content="post-1">
                <div class="bbWrapper">
                  <p>{op_pw_line}</p>
                  <a href="https://filecrypt.cc/Container/DEAD000001.html">Download</a>
                  <img src="https://filecrypt.cc/Stat/DEAD000001.png">
                </div>
              </article>
            </html>
            """

        # 1. Explicit OP-reference phrases inherit OP password when OP has one, else "".
        for op_line, expected_pw in (
            ("Passwort: op.secret.pw", "op.secret.pw"),
            ("Passwort: Kein Passwort", ""),
        ):
            for reply_line in (
                "Passwort: siehe Startpost",
                "Passwort: siehe Startpost.",
                "Passwort ist im Startpost",
                "Passwort: wie im Startpost",
            ):
                with self.subTest(op_line=op_line, reply_line=reply_line):
                    page1 = make_op_page(op_line)
                    page2 = f"""
                    <html>
                      <nav class="pageNavWrapper">
                        <ul class="pageNav-main">
                          <li class="pageNav-page"><a href="/thema/synthetic-op-inherit.820/">1</a></li>
                          <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-inherit.820/page-2">2</a></li>
                        </ul>
                      </nav>
                      <article class="message--post" id="js-post-20" data-content="post-20">
                        <div class="bbWrapper">
                          <p>{reply_line}</p>
                          <a href="https://ddownload.com/reup20">Download</a>
                        </div>
                      </article>
                    </html>
                    """
                    with (
                        patch(
                            "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                            return_value=MagicMock(),
                        ),
                        patch(
                            "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                            side_effect=lambda _s, method=None, target_url=None, _p1=page1, _p2=page2, **_k: (
                                FakeResponse(_p2, url=target_url)
                                if str(target_url).endswith("/page-2")
                                else FakeResponse(_p1, url=target_url)
                            ),
                        ),
                    ):
                        res = DownloadSource().get_download_links(
                            state,
                            f"{base_url}page-2#post-20",
                            ["ddownload"],
                            "Synthetic.Op.Inherit",
                            "",
                        )
                    self.assertEqual(expected_pw, res["password"])

        # 2. Omitted password on reupload inherits OP #1 password across:
        #    (a) unpinned multi-page walk, (b) pinned /page-2#post-20, (c) /posts/<id>/ with rel="canonical".
        op_with_pw = make_op_page("Passwort: op.secret.pw")
        reup_no_pw_page2 = """
        <html>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page"><a href="/thema/synthetic-op-inherit.820/">1</a></li>
              <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-inherit.820/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-20" data-content="post-20">
            <div class="bbWrapper">
              <p>Reupload</p>
              <a href="https://filecrypt.cc/Container/LIVE000020.html">Download</a>
              <img src="https://filecrypt.cc/Stat/LIVE000020.png">
            </div>
          </article>
        </html>
        """
        reup_canonical_post_page = f"""
        <html>
          <head>
            <link rel="canonical" href="{base_url}page-2" />
          </head>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page"><a href="/thema/synthetic-op-inherit.820/">1</a></li>
              <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-inherit.820/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-20" data-content="post-20">
            <div class="bbWrapper">
              <p>Reupload</p>
              <a href="https://filecrypt.cc/Container/LIVE000020.html">Download</a>
              <img src="https://filecrypt.cc/Stat/LIVE000020.png">
            </div>
          </article>
        </html>
        """

        for entry_url in (
            base_url,
            f"{base_url}page-2#post-20",
            "https://bx.invalid/posts/20/",
        ):
            with self.subTest(entry_url=entry_url):

                def fake_inherit_fetch(_s, method=None, target_url=None, **_k):
                    _ = method
                    if str(target_url).endswith("/posts/20/"):
                        return FakeResponse(reup_canonical_post_page, url=target_url)
                    if str(target_url).endswith("/page-2"):
                        return FakeResponse(reup_no_pw_page2, url=target_url)
                    return FakeResponse(op_with_pw, url=target_url)

                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        side_effect=fake_inherit_fetch,
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.check_links_online_status",
                        side_effect=lambda links, _s: [
                            [item[0], item[1]]
                            for item in links
                            if "LIVE000020" in item[0]
                        ],
                    ),
                ):
                    res = DownloadSource().get_download_links(
                        state,
                        entry_url,
                        ["ddownload"],
                        "Synthetic.Op.Inherit",
                        "",
                    )
                self.assertEqual(
                    [["https://filecrypt.cc/Container/LIVE000020.html", "filecrypt"]],
                    res["links"],
                )
                self.assertEqual("op.secret.pw", res["password"])

        # 3. Explicit passwordless declaration on reupload does NOT inherit OP password.
        for explicit_none_line in ("Passwort: Kein Passwort", "Passwort: keins"):
            with self.subTest(explicit_none_line=explicit_none_line):
                page2_explicit_none = f"""
                <html>
                  <nav class="pageNavWrapper">
                    <ul class="pageNav-main">
                      <li class="pageNav-page"><a href="/thema/synthetic-op-inherit.820/">1</a></li>
                      <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-inherit.820/page-2">2</a></li>
                    </ul>
                  </nav>
                  <article class="message--post" id="js-post-20" data-content="post-20">
                    <div class="bbWrapper">
                      <p>{explicit_none_line}</p>
                      <a href="https://filecrypt.cc/Container/LIVE000020.html">Download</a>
                      <img src="https://filecrypt.cc/Stat/LIVE000020.png">
                    </div>
                  </article>
                </html>
                """
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        side_effect=lambda _s, method=None, target_url=None, _p2=page2_explicit_none, **_k: (
                            FakeResponse(_p2, url=target_url)
                            if str(target_url).endswith("/page-2")
                            else FakeResponse(op_with_pw, url=target_url)
                        ),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.check_links_online_status",
                        side_effect=lambda links, _s: [
                            [item[0], item[1]]
                            for item in links
                            if "LIVE000020" in item[0]
                        ],
                    ),
                ):
                    res = DownloadSource().get_download_links(
                        state,
                        f"{base_url}page-2#post-20",
                        ["ddownload"],
                        "Synthetic.Op.Inherit",
                        "",
                    )
                self.assertEqual("", res["password"])

    def test_multiword_passwords_inline_boundaries_and_multiline_metadata(self):
        found_cases = (
            ("<div>Passwort: my secret pass</div>", "my secret pass"),
            (
                "<div>Passwort: my secret pass | Hoster: Rapidgator</div>",
                "my secret pass",
            ),
            (
                "<div>Passwort: my secret pass Hoster: Rapidgator</div>",
                "my secret pass",
            ),
            ("<div>Passwort: abc123 https://ddownload.com/file1</div>", "abc123"),
            ("<div>Passwort: my.pass!</div>", "my.pass!"),
        )
        for html, expected in found_cases:
            with self.subTest(html=html):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(
                    (expected, "found"), _extract_password_info_from_post(soup)
                )
                self.assertEqual(expected, _extract_password_from_post(soup))

        for html in (
            "<div>Passwort:<br>Gr\u00f6\u00dfe: 1520 MB</div>",
            "<div>Passwort:\nGr\u00f6\u00dfe: 1520 MB</div>",
        ):
            with self.subTest(html=html):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(
                    ("", "omitted"), _extract_password_info_from_post(soup)
                )
                self.assertEqual("", _extract_password_from_post(soup))

    def test_password_label_aliases_separatorless_and_parenthesized(self):
        cases = (
            ("<div>Entpackpasswort: abc123</div>", "abc123"),
            ("<div>Kennwort: abc123</div>", "abc123"),
            ("<div>Passwort abc123</div>", "abc123"),
            ("<div>Passwort (RAR): abc123</div>", "abc123"),
            ("<div>Passwort (7z): abc123</div>", "abc123"),
        )
        for html, expected in cases:
            with self.subTest(html=html):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(
                    (expected, "found"), _extract_password_info_from_post(soup)
                )
                self.assertEqual(expected, _extract_password_from_post(soup))

    def test_image_password_logs_warning_and_ignores_subsequent_text(self):
        state = make_shared_state()
        image_snippets = (
            '<div>Passwort: <img src="https://img.invalid/pw.png"><br>Viel Spa\u00df!<br>Gr\u00f6\u00dfe: 1520 MB</div>',
            '<div>Passwort:<br><a href="https://img.invalid/pw"><img src="https://img.invalid/pw.png"></a></div>',
        )
        for snippet in image_snippets:
            with self.subTest(snippet=snippet):
                soup = BeautifulSoup(snippet, "html.parser")
                with (
                    _capture_bx_warnings() as bx_logger,
                    self.assertLogs(bx_logger, level="WARNING") as captured,
                ):
                    info_result = _extract_password_info_from_post(soup)
                self.assertEqual(("", "image"), info_result)
                self.assertTrue(
                    any("image-based password" in line for line in captured.output)
                )

                thread_html = f"""
                <article class="message--post" id="js-post-910">
                  <div class="bbWrapper">
                    {snippet}
                    <a href="https://ddownload.com/imgpw910">Download</a>
                  </div>
                </article>
                """
                with (
                    _capture_bx_warnings() as bx_logger,
                    self.assertLogs(bx_logger, level="WARNING") as dl_captured,
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        return_value=FakeResponse(thread_html),
                    ),
                ):
                    dl_result = DownloadSource().get_download_links(
                        state,
                        "https://bx.invalid/thema/synthetic-imgpw.910/",
                        ["ddownload"],
                        "Synthetic ImgPw",
                        "",
                    )
                self.assertEqual("", dl_result["password"])
                self.assertEqual(
                    [["https://ddownload.com/imgpw910", "ddownload"]],
                    dl_result["links"],
                )
                self.assertTrue(
                    any("image-based password" in line for line in dl_captured.output)
                )

    def test_collection_release_matching_and_reupload_selection(self):
        state = make_shared_state()
        collection_url = "https://bx.invalid/thema/sample-pack-collection.830/"

        def make_pack_posts(start, end):
            blocks = []
            for idx in range(start, end + 1):
                blocks.append(
                    f"""
                    <article class="message--post" id="js-post-{idx}" data-content="post-{idx}">
                      <div class="bbWrapper">
                        <h3>Pack {idx:03d}</h3>
                        <p>Passwort: pw.pack.{idx:03d}</p>
                        <a href="https://ddownload.com/pack{idx:03d}file">Download</a>
                      </div>
                    </article>
                    """
                )
            return "\n".join(blocks)

        page1_direct = f"""
        <html>
          <h1 class="p-title-value">Sample Pack Collection 001 - 025</h1>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page pageNav-page--current"><a href="/thema/sample-pack-collection.830/">1</a></li>
              <li class="pageNav-page"><a href="/thema/sample-pack-collection.830/page-2">2</a></li>
            </ul>
          </nav>
          {make_pack_posts(1, 15)}
        </html>
        """
        page2_direct = f"""
        <html>
          <h1 class="p-title-value">Sample Pack Collection 001 - 025</h1>
          {make_pack_posts(16, 25)}
        </html>
        """

        # 1. Base URL of 2-page collection returns Pack 001 (even for integer-equivalent "Pack.1"), NOT Pack 025.
        for requested_title in ("Pack.001", "Pack.1"):
            with self.subTest(requested_title=requested_title):
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        side_effect=lambda _s, method=None, target_url=None, **_k: (
                            FakeResponse(page2_direct, url=target_url)
                            if str(target_url).endswith("/page-2")
                            else FakeResponse(page1_direct, url=target_url)
                        ),
                    ),
                ):
                    result = DownloadSource().get_download_links(
                        state,
                        collection_url,
                        ["ddownload"],
                        requested_title,
                        "",
                    )
                self.assertEqual(
                    [["https://ddownload.com/pack001file", "ddownload"]],
                    result["links"],
                )
                self.assertEqual("pw.pack.001", result["password"])

        # 2. Offline Pack 001 + online Pack 002 must return [] (never Pack 002).
        crypter_page1 = """
        <html>
          <h1 class="p-title-value">Sample Pack Collection</h1>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <h3>Pack 001</h3>
              <p>Passwort: pw.pack.001</p>
              <a href="https://filecrypt.cc/Container/OFFLINE001.html">Download</a>
              <img src="https://filecrypt.cc/Stat/OFFLINE001.png">
            </div>
          </article>
          <article class="message--post" id="js-post-2" data-content="post-2">
            <div class="bbWrapper">
              <h3>Pack 002</h3>
              <p>Passwort: pw.pack.002</p>
              <a href="https://filecrypt.cc/Container/ONLINE002.html">Download</a>
              <img src="https://filecrypt.cc/Stat/ONLINE002.png">
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(crypter_page1, url=collection_url),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.check_links_online_status",
                side_effect=lambda links, _s: [
                    [item[0], item[1]] for item in links if "ONLINE002" in item[0]
                ],
            ),
        ):
            offline_res = DownloadSource().get_download_links(
                state,
                collection_url,
                ["ddownload"],
                "Pack.001",
                "",
            )
        self.assertEqual([], offline_res["links"])
        self.assertEqual("", offline_res["password"])

        # 3. Offline Pack 001 + online Pack 001 reupload on page 2 returns page-2 Pack 001 reupload.
        crypter_page1_multipage = """
        <html>
          <h1 class="p-title-value">Sample Pack Collection</h1>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page pageNav-page--current"><a href="/thema/sample-pack-collection.830/">1</a></li>
              <li class="pageNav-page"><a href="/thema/sample-pack-collection.830/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <h3>Pack 001</h3>
              <p>Passwort: pw.pack.001</p>
              <a href="https://filecrypt.cc/Container/OFFLINE001.html">Download</a>
              <img src="https://filecrypt.cc/Stat/OFFLINE001.png">
            </div>
          </article>
          <article class="message--post" id="js-post-2" data-content="post-2">
            <div class="bbWrapper">
              <h3>Pack 002</h3>
              <p>Passwort: pw.pack.002</p>
              <a href="https://filecrypt.cc/Container/ONLINE002.html">Download</a>
              <img src="https://filecrypt.cc/Stat/ONLINE002.png">
            </div>
          </article>
        </html>
        """
        crypter_page2_reup = """
        <html>
          <h1 class="p-title-value">Sample Pack Collection</h1>
          <article class="message--post" id="js-post-30" data-content="post-30">
            <div class="bbWrapper">
              <h3>Pack 001</h3>
              <p>Reupload online!</p>
              <p>Passwort: pw.pack.001.reup</p>
              <a href="https://filecrypt.cc/Container/REUP001.html">Download</a>
              <img src="https://filecrypt.cc/Stat/REUP001.png">
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                side_effect=lambda _s, method=None, target_url=None, **_k: (
                    FakeResponse(crypter_page2_reup, url=target_url)
                    if str(target_url).endswith("/page-2")
                    else FakeResponse(crypter_page1_multipage, url=target_url)
                ),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.check_links_online_status",
                side_effect=lambda links, _s: [
                    [item[0], item[1]]
                    for item in links
                    if "ONLINE002" in item[0] or "REUP001" in item[0]
                ],
            ),
        ):
            reup_res = DownloadSource().get_download_links(
                state,
                collection_url,
                ["ddownload"],
                "Pack.001",
                "",
            )
        self.assertEqual(
            [["https://filecrypt.cc/Container/REUP001.html", "filecrypt"]],
            reup_res["links"],
        )
        self.assertEqual("pw.pack.001.reup", reup_res["password"])

    def test_single_release_op_prose_conversational_reups_and_quoted_reups(self):
        state = make_shared_state()

        # 1. Single-release OP with plot description, NFO text, and greeting still matches.
        op_prose_url = "https://bx.invalid/thema/sample-movie-2026-german-1080p-bluray-x264-grp.940/"
        op_prose_html = """
        <html>
          <h1 class="p-title-value">Sample Movie 2026 German 1080p BluRay x264 - GRP</h1>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <p>Handlung: Ein geheimnisvolles Artefakt taucht in der Stadt auf.</p>
              <pre>General
Complete name: Sample.Movie.2026.German.1080p.BluRay.x264-GRP.mkv
Format: Matroska</pre>
              <p>Viel Spa\u00df beim Anschauen!</p>
              <p>Passwort: op.prose.pw</p>
              <a href="https://ddownload.com/opprose940">Download</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(op_prose_html, url=op_prose_url),
            ),
        ):
            op_res = DownloadSource().get_download_links(
                state,
                op_prose_url,
                ["ddownload"],
                "Sample.Movie.2026.German.1080p.BluRay.x264-GRP",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/opprose940", "ddownload"]], op_res["links"]
        )
        self.assertEqual("op.prose.pw", op_res["password"])

        # 2. Conversational single-release reuploads match in single-release threads.
        single_reup_url = "https://bx.invalid/thema/sample-movie-2026.941/"
        single_op_offline = """
        <html>
          <h1 class="p-title-value">Sample Movie 2026 German 1080p BluRay x264 - GRP</h1>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page pageNav-page--current"><a href="/thema/sample-movie-2026.941/">1</a></li>
              <li class="pageNav-page"><a href="/thema/sample-movie-2026.941/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <p>Passwort: single.op.pw</p>
              <a href="https://filecrypt.cc/Container/OFFLINE941.html">Download</a>
              <img src="https://filecrypt.cc/Stat/OFFLINE941.png">
            </div>
          </article>
        </html>
        """
        conversational_phrases = (
            "Links wurden erneuert, viel Spa\u00df!",
            "Neuer Mirror auf Rapidgator!",
            "Hier der Reupload!",
            "Neu hochgeladen",
            "Habe es neu geuppt",
            "Link gefixt",
        )
        for phrase in conversational_phrases:
            with self.subTest(phrase=phrase):
                page2_reup = f"""
                <html>
                  <h1 class="p-title-value">Sample Movie 2026 German 1080p BluRay x264 - GRP</h1>
                  <article class="message--post" id="js-post-25" data-content="post-25">
                    <div class="bbWrapper">
                      <p>{phrase}</p>
                      <a href="https://filecrypt.cc/Container/LIVE941.html">Download</a>
                      <img src="https://filecrypt.cc/Stat/LIVE941.png">
                    </div>
                  </article>
                </html>
                """
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        side_effect=lambda _s, method=None, target_url=None, _p2=page2_reup, **_k: (
                            FakeResponse(_p2, url=target_url)
                            if str(target_url).endswith("/page-2")
                            else FakeResponse(single_op_offline, url=target_url)
                        ),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.check_links_online_status",
                        side_effect=lambda links, _s: [
                            [item[0], item[1]] for item in links if "LIVE941" in item[0]
                        ],
                    ),
                ):
                    res = DownloadSource().get_download_links(
                        state,
                        single_reup_url,
                        ["rapidgator"],
                        "Sample.Movie.2026.German.1080p.BluRay.x264-GRP",
                        "",
                    )
                self.assertEqual(
                    [["https://filecrypt.cc/Container/LIVE941.html", "filecrypt"]],
                    res["links"],
                )
                self.assertEqual("single.op.pw", res["password"])

        # 3. Quoted collection reupload with conversational text matches via quote fallback.
        col_url = "https://bx.invalid/thema/sample-pack-collection.942/"
        col_p1 = """
        <html>
          <h1 class="p-title-value">Sample Pack Collection</h1>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page pageNav-page--current"><a href="/thema/sample-pack-collection.942/">1</a></li>
              <li class="pageNav-page"><a href="/thema/sample-pack-collection.942/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <h3>Pack 001</h3>
              <p>Passwort: pw.col.001</p>
              <a href="https://filecrypt.cc/Container/COLOFF001.html">Download</a>
              <img src="https://filecrypt.cc/Stat/COLOFF001.png">
            </div>
          </article>
          <article class="message--post" id="js-post-2" data-content="post-2">
            <div class="bbWrapper">
              <h3>Pack 002</h3>
              <a href="https://filecrypt.cc/Container/COLON002.html">Download</a>
              <img src="https://filecrypt.cc/Stat/COLON002.png">
            </div>
          </article>
        </html>
        """
        col_p2 = """
        <html>
          <h1 class="p-title-value">Sample Pack Collection</h1>
          <article class="message--post" id="js-post-30" data-content="post-30">
            <div class="bbWrapper">
              <blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="OP">
                <div class="bbCodeBlock-title">OP schrieb:</div>
                <div class="bbCodeBlock-content">Pack 001</div>
              </blockquote>
              <p>Reup auf Rapidgator, viel Spa\u00df!</p>
              <a href="https://filecrypt.cc/Container/COLREUP001.html">Download</a>
              <img src="https://filecrypt.cc/Stat/COLREUP001.png">
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                side_effect=lambda _s, method=None, target_url=None, **_k: (
                    FakeResponse(col_p2, url=target_url)
                    if str(target_url).endswith("/page-2")
                    else FakeResponse(col_p1, url=target_url)
                ),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.check_links_online_status",
                side_effect=lambda links, _s: [
                    [item[0], item[1]]
                    for item in links
                    if "COLON002" in item[0] or "COLREUP001" in item[0]
                ],
            ),
        ):
            quoted_res = DownloadSource().get_download_links(
                state,
                col_url,
                ["rapidgator"],
                "Pack.001",
                "",
            )
        self.assertEqual(
            [["https://filecrypt.cc/Container/COLREUP001.html", "filecrypt"]],
            quoted_res["links"],
        )
        self.assertEqual("pw.col.001", quoted_res["password"])

    def test_mirror_labeled_headings_and_release_group_suffix_after_codec(self):
        state = make_shared_state()

        # 1. Mirror-labeled headings inside a single-release post must NOT drop links.
        mirror_headings_html = """
        <html>
          <article class="message--post" id="js-post-950">
            <div class="bbWrapper">
              <h3>Movie.Title.2026.German.1080p.BluRay.x264-GRP</h3>
              <b>Rapidgator Mirror</b><br>
              <a href="https://rg.to/file/111111111111/movie.rar">Download</a><br>
              <b>DDownload Mirror</b><br>
              <a href="https://ddownload.com/222222222222">Download</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(mirror_headings_html),
            ),
        ):
            mirror_res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/movie-title-2026.950/",
                ["rapidgator", "ddownload"],
                "Movie.Title.2026.German.1080p.BluRay.x264-GRP",
                "",
            )
        self.assertEqual(
            [
                ["https://rg.to/file/111111111111/movie.rar", "rapidgator"],
                ["https://ddownload.com/222222222222", "ddownload"],
            ],
            mirror_res["links"],
        )

        # 2. Release group suffix (-GRP) after codec in requested title matches heading without -GRP.
        for requested_title in (
            "Movie.2026.German.1080p.BluRay.x264-GRP",
            "Movie.2026.German.1080p.BluRay.h265-GRP",
        ):
            with self.subTest(requested_title=requested_title):
                no_grp_html = """
                <html>
                  <h1 class="p-title-value">Movie 2026 German 1080p BluRay</h1>
                  <article class="message--post" id="js-post-951">
                    <div class="bbWrapper">
                      <h3>Movie 2026 German 1080p BluRay</h3>
                      <a href="https://ddownload.com/nogrp951">Download</a>
                    </div>
                  </article>
                </html>
                """
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        return_value=FakeResponse(no_grp_html),
                    ),
                ):
                    grp_res = DownloadSource().get_download_links(
                        state,
                        "https://bx.invalid/thema/movie-2026.951/",
                        ["ddownload"],
                        requested_title,
                        "",
                    )
                self.assertEqual(
                    [["https://ddownload.com/nogrp951", "ddownload"]],
                    grp_res["links"],
                )

    def test_english_pass_title_words_and_additional_op_reference_prose(self):
        # 1. English title words containing "Pass" must NOT parse following numbers as password.
        for html in ("<div>Season Pass 2026</div>", "<div>Boarding Pass 2</div>"):
            with self.subTest(html=html):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(
                    ("", "omitted"), _extract_password_info_from_post(soup)
                )
                self.assertEqual("", _extract_password_from_post(soup))

        # 2. Additional OP-reference prose forms return ("", "see_op") and inherit OP #1 password.
        state = make_shared_state()
        thread_url = "https://bx.invalid/thema/synthetic-op-ref-extra.952/"
        op_page = """
        <html>
          <nav class="pageNavWrapper">
            <ul class="pageNav-main">
              <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-ref-extra.952/">1</a></li>
              <li class="pageNav-page"><a href="/thema/synthetic-op-ref-extra.952/page-2">2</a></li>
            </ul>
          </nav>
          <article class="message--post" id="js-post-1" data-content="post-1">
            <div class="bbWrapper">
              <p>Passwort: op.secret.pw</p>
              <a href="https://filecrypt.cc/Container/DEAD952.html">Download</a>
            </div>
          </article>
        </html>
        """
        for phrase in (
            "Passwort siehe oben",
            "Passwort: siehe oben",
            "Passwort: wie oben",
            "Passwort: im #1",
        ):
            with self.subTest(phrase=phrase):
                soup = BeautifulSoup(f"<div>{phrase}</div>", "html.parser")
                self.assertEqual(("", "see_op"), _extract_password_info_from_post(soup))
                self.assertEqual("", _extract_password_from_post(soup))

                page2_html = f"""
                <html>
                  <nav class="pageNavWrapper">
                    <ul class="pageNav-main">
                      <li class="pageNav-page"><a href="/thema/synthetic-op-ref-extra.952/">1</a></li>
                      <li class="pageNav-page pageNav-page--current"><a href="/thema/synthetic-op-ref-extra.952/page-2">2</a></li>
                    </ul>
                  </nav>
                  <article class="message--post" id="js-post-20" data-content="post-20">
                    <div class="bbWrapper">
                      <p>{phrase}</p>
                      <a href="https://ddownload.com/reup952">Download</a>
                    </div>
                  </article>
                </html>
                """
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        side_effect=lambda _s, method=None, target_url=None, _p2=page2_html, **_k: (
                            FakeResponse(_p2, url=target_url)
                            if str(target_url).endswith("/page-2")
                            else FakeResponse(op_page, url=target_url)
                        ),
                    ),
                ):
                    res = DownloadSource().get_download_links(
                        state,
                        f"{thread_url}page-2#post-20",
                        ["ddownload"],
                        "Synthetic.Op.Ref.Extra",
                        "",
                    )
                self.assertEqual("op.secret.pw", res["password"])

    def test_spoiler_button_title_password_single_multisection_and_image_warning(self):
        state = make_shared_state()

        # 1. Single-post [SPOILER="Passwort"] button-title.
        single_spoiler_html = """
        <article class="message--post" id="js-post-953">
          <div class="bbWrapper">
            <div class="bbCodeSpoiler">
              <button class="bbCodeSpoiler-button"><span class="bbCodeSpoiler-button-title">Passwort</span></button>
              <div class="bbCodeSpoiler-content">pw1</div>
            </div>
            <a href="https://ddownload.com/spoiler953">Download</a>
          </div>
        </article>
        """
        single_soup = BeautifulSoup(single_spoiler_html, "html.parser").select_one(
            "article.message--post"
        )
        self.assertEqual(
            ("pw1", "found"), _extract_password_info_from_post(single_soup)
        )

        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(single_spoiler_html),
            ),
        ):
            single_res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-spoiler-btn.953/",
                ["ddownload"],
                "Synthetic.Spoiler.Btn",
                "",
            )
        self.assertEqual("pw1", single_res["password"])

        # 2. Multi-section post with [SPOILER="Passwort"] button-title per section.
        multi_spoiler_html = """
        <article class="message--post" id="js-post-954">
          <div class="bbWrapper">
            <h3>Pack 001</h3>
            <div class="bbCodeSpoiler">
              <button class="bbCodeSpoiler-button"><span class="bbCodeSpoiler-button-title">Passwort</span></button>
              <div class="bbCodeSpoiler-content">pw1</div>
            </div>
            <a href="https://ddownload.com/spack001">Download</a>

            <h3>Pack 002</h3>
            <div class="bbCodeSpoiler">
              <button class="bbCodeSpoiler-button"><span class="bbCodeSpoiler-button-title">Passwort</span></button>
              <div class="bbCodeSpoiler-content">pw2</div>
            </div>
            <a href="https://ddownload.com/spack002">Download</a>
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
                return_value=FakeResponse(multi_spoiler_html),
            ),
        ):
            multi_res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-spoiler-multi.954/",
                ["ddownload"],
                "Pack.001",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/spack001", "ddownload"]], multi_res["links"]
        )
        self.assertEqual("pw1", multi_res["password"])

        # 3. Same multi-section Pack 001 spoiler containing an <img> logs WARNING and returns "".
        multi_spoiler_img_html = """
        <article class="message--post" id="js-post-955">
          <div class="bbWrapper">
            <h3>Pack 001</h3>
            <div class="bbCodeSpoiler">
              <button class="bbCodeSpoiler-button"><span class="bbCodeSpoiler-button-title">Passwort</span></button>
              <div class="bbCodeSpoiler-content"><img src="https://img.invalid/pw.png"></div>
            </div>
            <a href="https://ddownload.com/spackimg001">Download</a>

            <h3>Pack 002</h3>
            <div class="bbCodeSpoiler">
              <button class="bbCodeSpoiler-button"><span class="bbCodeSpoiler-button-title">Passwort</span></button>
              <div class="bbCodeSpoiler-content">pw2</div>
            </div>
            <a href="https://ddownload.com/spackimg002">Download</a>
          </div>
        </article>
        """
        with (
            _capture_bx_warnings() as bx_logger,
            self.assertLogs(bx_logger, level="WARNING") as captured,
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(multi_spoiler_img_html),
            ),
        ):
            img_res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/synthetic-spoiler-img.955/",
                ["ddownload"],
                "Pack.001",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/spackimg001", "ddownload"]], img_res["links"]
        )
        self.assertEqual("", img_res["password"])
        self.assertTrue(any("image-based password" in line for line in captured.output))

    def test_short_hyphenated_underscored_crypter_urls_and_plaintext_multipack_isolation(
        self,
    ):
        state = make_shared_state()

        # 1. Targeted generic reupload with short/hyphenated/underscored crypter URLs is NOT rejected.
        crypter_urls = (
            "https://tolink.to/f/a1b2c",
            "https://filecrypt.cc/Container/12345.html",
            "https://keeplinks.org/p/9kL2x",
            "https://hide.cx/container/a1b-2c",
            "https://filecrypt.cc/Container/A1B2_3.html",
        )
        for crypter_url in crypter_urls:
            with self.subTest(crypter_url=crypter_url):
                post_html = f"""
                <html>
                  <article class="message--post" id="js-post-45" data-content="post-45">
                    <div class="bbWrapper">
                      <p>Reupload online!</p>
                      <a href="{crypter_url}">Download</a>
                    </div>
                  </article>
                </html>
                """
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        return_value=FakeResponse(
                            post_html,
                            url="https://bx.invalid/thema/sample-movie-2026.960/page-2#post-45",
                        ),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.check_links_online_status",
                        side_effect=lambda links, _s: [
                            [item[0], item[1]] for item in links
                        ],
                    ),
                ):
                    res = DownloadSource().get_download_links(
                        state,
                        "https://bx.invalid/thema/sample-movie-2026.960/page-2#post-45",
                        ["ddownload", "rapidgator"],
                        "Sample.Movie.2026.1080p",
                        "",
                    )
                self.assertEqual(1, len(res["links"]))
                self.assertEqual(crypter_url, res["links"][0][0])

        # 2. Plain-text <br>-separated 2-pack post isolates Pack 002 without leaking pw1.
        plaintext_pack_html = """
        <html>
          <h1 class="p-title-value">Sample Pack Collection</h1>
          <article class="message--post" id="js-post-961" data-content="post-961">
            <div class="bbWrapper">
              Sample Pack 001<br>
              Passwort: pw1<br>
              https://ddownload.com/ppack001<br><br>
              Sample Pack 002<br>
              https://ddownload.com/ppack002
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(plaintext_pack_html),
            ),
        ):
            pack2_res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/sample-pack-collection.961/",
                ["ddownload"],
                "Sample.Pack.002",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/ppack002", "ddownload"]], pack2_res["links"]
        )
        self.assertEqual("", pack2_res["password"])

    def test_bare_part_and_teil_archive_labels_do_not_drop_direct_links(self):
        state = make_shared_state()
        cases = (
            (
                "part_paragraphs",
                """
                <article class="message--post" id="js-post-970">
                  <div class="bbWrapper">
                    <p>Sample.Movie.2026.German.1080p.WEB-DL.x264-GRP</p>
                    <p>Part 1<br><a href="https://rapidgator.net/file/1111111111/part1.rar">Download</a></p>
                    <p>Part 2<br><a href="https://rapidgator.net/file/2222222222/part2.rar">Download</a></p>
                  </div>
                </article>
                """,
            ),
            (
                "teil_bold",
                """
                <article class="message--post" id="js-post-971">
                  <div class="bbWrapper">
                    <p>Sample.Movie.2026.German.1080p.WEB-DL.x264-GRP</p>
                    <b>Teil 1</b><br><a href="https://rapidgator.net/file/1111111111/part1.rar">Download</a><br>
                    <b>Teil 2</b><br><a href="https://rapidgator.net/file/2222222222/part2.rar">Download</a>
                  </div>
                </article>
                """,
            ),
        )
        for label, html in cases:
            with self.subTest(label=label):
                with (
                    patch(
                        "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                        return_value=MagicMock(),
                    ),
                    patch(
                        "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                        return_value=FakeResponse(html),
                    ),
                ):
                    res = DownloadSource().get_download_links(
                        state,
                        "https://bx.invalid/thema/sample-movie-2026.970/",
                        ["rapidgator"],
                        "Sample.Movie.2026.German.1080p.WEB-DL.x264-GRP",
                        "",
                    )
                self.assertEqual(
                    [
                        [
                            "https://rapidgator.net/file/1111111111/part1.rar",
                            "rapidgator",
                        ],
                        [
                            "https://rapidgator.net/file/2222222222/part2.rar",
                            "rapidgator",
                        ],
                    ],
                    res["links"],
                )

    def test_xenforo_bold_metadata_headings_do_not_split_single_release_post(self):
        state = make_shared_state()
        html = """
        <html>
          <h1 class="p-title-value">Sample Movie 2026 German 1080p BluRay x265 - GRP</h1>
          <article class="message--post" id="js-post-972">
            <div class="bbWrapper">
              <b>Sample.Movie.2026.German.1080p.BluRay.x265-GRP</b><br>
              <b>Laufzeit</b><br>105 min <a href="https://ddownload.com/meta1">Link 1</a><br>
              <b>Hoster</b><br>DDownload <a href="https://ddownload.com/meta2">Link 2</a><br>
              <b>Kein Passwort</b><br><a href="https://ddownload.com/meta3">Link 3</a><br>
              <b>Backup Links</b><br><a href="https://ddownload.com/meta4">Link 4</a><br>
              <b>Gr\u00f6\u00dfe</b><br>4,2 GB <a href="https://ddownload.com/meta5">Link 5</a><br>
              <b>&gt;&gt; DOWNLOAD &lt;&lt;</b><br><a href="https://ddownload.com/meta6">Link 6</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(html),
            ),
        ):
            res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/sample-movie-2026.972/",
                ["ddownload"],
                "Sample.Movie.2026.German.1080p.BluRay.x265-GRP",
                "",
            )
        self.assertEqual(
            [
                ["https://ddownload.com/meta1", "ddownload"],
                ["https://ddownload.com/meta2", "ddownload"],
                ["https://ddownload.com/meta3", "ddownload"],
                ["https://ddownload.com/meta4", "ddownload"],
                ["https://ddownload.com/meta5", "ddownload"],
                ["https://ddownload.com/meta6", "ddownload"],
            ],
            res["links"],
        )
        self.assertEqual("", res["password"])

    def test_explicit_pass_beats_captcha_prose_with_link_password(self):
        with_explicit_pass = BeautifulSoup(
            """
            <div class="bbWrapper">
              <p>Enter the captcha code and the link password below</p>
              <p>Pass: mypw99</p>
            </div>
            """,
            "html.parser",
        )
        self.assertEqual(
            ("mypw99", "found"), _extract_password_info_from_post(with_explicit_pass)
        )
        self.assertEqual("mypw99", _extract_password_from_post(with_explicit_pass))

        prose_only = BeautifulSoup(
            """
            <div class="bbWrapper">
              <p>Enter the captcha code and the link password here</p>
            </div>
            """,
            "html.parser",
        )
        self.assertEqual(("", "omitted"), _extract_password_info_from_post(prose_only))
        self.assertEqual("", _extract_password_from_post(prose_only))

    def test_deutschland_vs_germany_country_synonym_matches_without_conflict(self):
        state = make_shared_state()
        html = """
        <html>
          <h1 class="p-title-value">Sample Magazine Deutschland Januar 2027</h1>
          <article class="message--post" id="js-post-975">
            <div class="bbWrapper">
              <h3>Sample Magazine Germany - Januar 2027</h3>
              <a href="https://ddownload.com/de_syn_2027">Download</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(html),
            ),
        ):
            res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/sample-magazine-deutschland-januar-2027.975/",
                ["ddownload"],
                "Sample.Magazine.Deutschland.Januar.2027",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/de_syn_2027", "ddownload"]],
            res["links"],
        )

    def test_mediainfo_spec_summary_bold_line_does_not_split_post(self):
        state = make_shared_state()
        html = """
        <html>
          <h1 class="p-title-value">Sample Movie 2018 German AC3 DL 1080p BluRay x265 - GRP</h1>
          <article class="message--post" id="js-post-976">
            <div class="bbWrapper">
              <b>Sample.Movie.2018.German.AC3.DL.1080p.BluRay.x265-GRP</b><br>
              <b>Sample Alternate (2018)</b><br>
              <a href="https://gofile.io/d/AbCdEf12">Gofile</a><br>
              <b>HEVC \u00b7 1920\u00d7804 \u00b7 24 fps \u00b7 753 kb/s</b><br>
              <a href="https://filecrypt.cc/Container/MEDIAINFO1.html">FileCrypt 1</a><br>
              <a href="https://filecrypt.cc/Container/MEDIAINFO2.html">FileCrypt 2</a><br>
              <a href="https://keeplinks.org/p/mi3k9x">Keeplinks</a><br>
              <a href="https://hide.cx/container/mi4a-1b">Hide</a>
            </div>
          </article>
        </html>
        """
        with (
            patch(
                "quasarr.search.sources.templates.bx.download.retrieve_and_validate_session",
                return_value=MagicMock(),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.fetch_via_requests_session",
                return_value=FakeResponse(html),
            ),
            patch(
                "quasarr.search.sources.templates.bx.download.check_links_online_status",
                side_effect=lambda links, _s: [[item[0], item[1]] for item in links],
            ),
        ):
            res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/sample-movie-2018.976/",
                ["gofile", "ddownload", "rapidgator"],
                "Sample.Movie.2018.German.AC3.DL.1080p.BluRay.x265-GRP",
                "",
            )
        self.assertEqual(
            [
                "https://gofile.io/d/AbCdEf12",
                "https://filecrypt.cc/Container/MEDIAINFO1.html",
                "https://filecrypt.cc/Container/MEDIAINFO2.html",
                "https://keeplinks.org/p/mi3k9x",
                "https://hide.cx/container/mi4a-1b",
            ],
            [item[0] for item in res["links"]],
        )

    def test_malformed_ipv6_bracket_urls_do_not_crash_download_helpers(self):
        malformed_urls = (
            "https://[bad]/file.rar",
            "https://hoster.invalid[bad]/Sample.Movie.2026.rar",
            "https://[tag/part1.rar",
            "https://hoster.invalid/[tag]/issue.pdf",
        )
        for bad_url in malformed_urls:
            with self.subTest(bad_url=bad_url):
                self.assertIsInstance(_normalize_mirror_name(bad_url), str)
                self.assertIsNone(_detect_direct_hoster(bad_url))
                self.assertEqual("", _meaningful_url_filename(bad_url))

        state = make_shared_state()
        html = """
        <article class="message--post" id="js-post-977">
          <div class="bbWrapper">
            <h3>Sample.Movie.2026.German.1080p.WEB-DL.x264-GRP</h3>
            <p>Bad link: https://[bad]/broken.rar https://hoster.invalid[bad]/broken2.rar</p>
            <a href="https://[bad]/broken.rar">Broken</a><br>
            <a href="https://ddownload.com/valid977">Valid Download</a>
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
                return_value=FakeResponse(html),
            ),
        ):
            res = DownloadSource().get_download_links(
                state,
                "https://bx.invalid/thema/sample-movie-2026.977/",
                ["ddownload"],
                "Sample.Movie.2026.German.1080p.WEB-DL.x264-GRP",
                "",
            )
        self.assertEqual(
            [["https://ddownload.com/valid977", "ddownload"]],
            res["links"],
        )


if __name__ == "__main__":
    unittest.main()
