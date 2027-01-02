# -*- coding: utf-8 -*-
"""BY runs as a bundled template package around its site code."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup

from quasarr.search.sources import templates
from quasarr.search.sources.templates.by import search as by_search

FEED = """<table class="AUDIO_ITEMLIST"><tr><td><table class="AUDIO_ITEM"><tr><th>
<h1><a href="/category/HD/Movie-A-2026.html" title="Movie A 2026 German DL 1080p BluRay x264-GRP">Movie A 2026 German DL 1080p BluRay x264-GRP</a></h1></th></tr>
<tr height="25"><td><p>Erstellt am:</p></td><td><p>05.11.26 13:05</p></td></tr>
<tr height="25"><td><p>Größe:</p></td><td><p>4,59 GB</p></td></tr>
</table></td></tr></table>"""


class BYTemplateTests(unittest.TestCase):
    def test_template_keeps_the_capabilities(self):
        with patch(
            "quasarr.providers.shared_state.values",
            {"config": lambda _s: {"by": "source.invalid"}},
        ):
            source = templates._load("by")
        self.assertEqual([2000, 3000, 5000, 7000], source.supported_categories)
        self.assertTrue(source.supports_phrase)
        self.assertTrue(source.supports_date_numbering)

    def test_feed_sizes_respect_their_unit(self):
        state = SimpleNamespace(values={})
        with patch.object(by_search, "generate_download_link", return_value="x"):
            releases = by_search.Source()._parse_posts(
                BeautifulSoup(FEED, "html.parser"),
                state,
                "https://source.invalid",
                "source.invalid",
                search_category=2000,
            )
        self.assertEqual(
            "Movie.A.2026.German.DL.1080p.BluRay.x264-GRP",
            releases[0]["details"]["title"],
        )
        # 4,59 GB used to be reported as 4.59 MB
        self.assertEqual(4700 * 1024 * 1024, releases[0]["details"]["size"])

    def test_a_title_that_starts_with_a_number_is_not_a_size(self):
        page = """<table class="DEFAULT_ITEMLIST">
        <tr><td><p class="TITLE"><a href="/a">21 Synthetic - Album (2026) MP3 320</a></p></td>
        <td>02.01.27 15:04</td></tr>
        <tr><td><p class="TITLE"><a href="/b">9synthetic - Album (2026) MP3 320</a></p></td>
        <td>02.01.27 15:04</td><td>120,5 MB</td></tr></table>"""
        with patch.object(by_search, "generate_download_link", return_value="x"):
            releases = by_search.Source()._parse_posts(
                BeautifulSoup(page, "html.parser"),
                SimpleNamespace(values={}),
                "https://source.invalid",
                "source.invalid",
                search_category=3000,
            )
        self.assertEqual(
            [0, 120 * 1024 * 1024], [r["details"]["size"] for r in releases]
        )

    def test_dates_are_german_time(self):
        for written, expected in (
            ("02.01.27 15:04", "Sat, 02 Jan 2027 14:04:00 +0000"),
            ("20.07.26 17:48", "Mon, 20 Jul 2026 15:48:00 +0000"),
            ("unknown", ""),
        ):
            with self.subTest(written=written):
                self.assertEqual(expected, by_search._convert_to_rss_date(written))


if __name__ == "__main__":
    unittest.main()
