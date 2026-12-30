# -*- coding: utf-8 -*-

import time
import unittest
from unittest.mock import MagicMock, patch

import requests

from quasarr.search.sources.templates.he import search as he

RELATIVE = "relative"


def _url(number):
    return f"https://source.invalid/synthetic-show-{number}/"


def _published(number):
    weekday = ("Wed", "Thu", "Fri")[number - 1]
    return f"{weekday}, {number:02d} Oct 2031 12:00:00 +0000"


def _post(number, date=True, imdb=True):
    html = "<html>"
    if date:
        html += (
            '<meta itemprop="datePublished" '
            f'content="2031-10-{number:02d}T12:00:00+00:00"/>'
        )
    if imdb:
        html += f'<a href="https://www.imdb.com/title/tt{number:07d}/">i</a>'
    return html


class HePostFactsTests(unittest.TestCase):
    def setUp(self):
        he._post_facts.clear()
        self.addCleanup(he._post_facts.clear)
        self.listed = []
        self.posts = {}
        self.requested = []
        self.issues = MagicMock()

    def _get(self, url, **kwargs):
        self.requested.append(url)
        response = MagicMock(ok=True)
        if "params" in kwargs:
            html = "".join(
                f'<div class="item"><div class="data"><h5><a href="{_url(n)}">'
                f"Synthetic.Show.S01E{n:02d}.1080p.WEB.h264-GRP – 1.2 GB</a></h5>"
                '<span class="post-time">Posted 2 days ago</span></div></div>'
                for n in self.listed
            )
        else:
            html = self.posts[url]
            if isinstance(html, Exception):
                raise html
            if isinstance(html, tuple):
                response.ok, html = html
        response.content = html.encode("utf-8")
        return response

    def _poll(self, *numbers, search_string=""):
        """Read the listing once: {post: (date, IMDb ID)} and the posts opened."""
        self.listed = numbers
        self.requested = []
        for number in numbers:
            self.posts.setdefault(_url(number), _post(number))
        shared_state = MagicMock()
        shared_state.values = {
            "user_agent": "test-agent",
            "config": lambda section: {"he": "source.invalid"},
        }
        with (
            patch.object(he.requests, "get", side_effect=self._get),
            patch.object(he, "_parse_posted_ago", return_value=RELATIVE),
            patch.object(he, "generate_download_link", return_value="link"),
            patch.object(he, "get_localized_title", return_value="Synthetic Show"),
            patch.object(he, "get_year", return_value=None),
            patch.object(he, "is_valid_release", return_value=True),
            patch.object(he, "clear_hostname_issue"),
            patch.object(he, "mark_hostname_issue", self.issues),
        ):
            releases = he.Source().search(
                shared_state, time.time(), 5000, search_string
            )
        found = {
            release["details"]["source"]: (
                release["details"]["date"],
                release["details"]["imdb_id"],
            )
            for release in releases
        }
        return found, self.requested[1:]

    def test_second_poll_only_reads_the_listing(self):
        first, opened = self._poll(1, 2, 3)
        self.assertEqual([_url(1), _url(2), _url(3)], opened)

        second, opened = self._poll(1, 2, 3)

        self.assertEqual([], opened)
        self.assertEqual(1, len(self.requested))
        self.assertEqual(first, second)
        self.assertEqual((_published(2), "tt0000002"), second[_url(2)])

    def test_new_post_is_the_only_one_opened(self):
        self._poll(1, 2)

        found, opened = self._poll(3, 1, 2)

        self.assertEqual([_url(3)], opened)
        self.assertEqual((_published(3), "tt0000003"), found[_url(3)])

    def test_failed_post_keeps_its_own_data_and_is_read_again(self):
        self.posts[_url(2)] = requests.ConnectionError("reset")

        found, _opened = self._poll(1, 2)

        self.assertEqual((_published(1), "tt0000001"), found[_url(1)])
        self.assertEqual((RELATIVE, None), found[_url(2)])
        self.issues.assert_called_once()

        self.posts[_url(2)] = _post(2)
        found, opened = self._poll(1, 2)

        self.assertEqual([_url(2)], opened)
        self.assertEqual((_published(2), "tt0000002"), found[_url(2)])

    def test_failed_post_is_not_dropped_for_the_previous_posts_imdb_id(self):
        self.posts[_url(2)] = requests.Timeout("hanging")

        found, _opened = self._poll(1, 2, search_string="tt0000009")

        self.assertEqual({_url(2): (RELATIVE, "tt0000009")}, found)

    def test_incomplete_and_error_pages_are_read_again(self):
        self.posts[_url(1)] = _post(1, imdb=False)
        self.posts[_url(2)] = _post(2, date=False)
        self.posts[_url(3)] = (False, _post(3))

        found, _opened = self._poll(1, 2, 3)

        self.assertEqual((_published(1), None), found[_url(1)])
        self.assertEqual((RELATIVE, "tt0000002"), found[_url(2)])
        _found, opened = self._poll(1, 2, 3)
        self.assertEqual([_url(1), _url(2), _url(3)], opened)

    def test_search_reuses_feed_facts_and_still_checks_the_imdb_id(self):
        self._poll(1, 2)

        found, opened = self._poll(1, 2, search_string="tt0000002")

        self.assertEqual([], opened)
        self.assertEqual({_url(2): (_published(2), "tt0000002")}, found)

    def test_facts_expire_without_being_extended_by_use(self):
        clock = time.monotonic()
        with patch.object(he.time, "monotonic", side_effect=lambda: clock):
            self._poll(1)
            clock += he._POST_FACTS_TTL_SECONDS - 1
            self.assertEqual([], self._poll(1)[1])
            clock += 1
            self.assertEqual([_url(1)], self._poll(1)[1])
            self.assertEqual([], self._poll(1)[1])

    def test_oldest_facts_make_room_for_new_ones(self):
        with patch.object(he, "_POST_FACTS_MAX_ENTRIES", 2):
            self._poll(1, 2, 3)

            self.assertEqual([_url(2), _url(3)], list(he._post_facts))
            self.assertEqual([], self._poll(2, 3)[1])
            self.assertEqual([_url(1)], self._poll(1)[1])

    def test_link_without_a_usable_id_keeps_the_date(self):
        self.posts[_url(1)] = _post(1, imdb=False) + (
            '<a href="https://www.imdb.com/title/TT0000001/">i</a>'
        )

        found, _opened = self._poll(1)

        self.assertEqual((_published(1), None), found[_url(1)])
        self.issues.assert_not_called()


if __name__ == "__main__":
    unittest.main()
