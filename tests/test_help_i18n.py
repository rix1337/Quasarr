"""Every text of the Help page has a catalog entry in each language."""

import re
import unittest
from html.parser import HTMLParser
from unittest.mock import patch

from test_sites_i18n import catalogs

from quasarr.web import categories as categories_page
from quasarr.web import help as help_page
from quasarr.web.userscript import SCRIPTS

# Elements whose text the browser never translates.
SKIPPED = {"script", "style", "pre", "code"}


class _Texts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.texts = set()

    def handle_starttag(self, tag, attrs):
        if tag in ("img", "br", "link", "meta", "input"):
            return
        skip = tag in SKIPPED or ("translate", "no") in attrs
        self.stack.append(skip or bool(self.stack and self.stack[-1]))

    def handle_endtag(self, tag):
        if tag not in ("img", "br", "link", "meta", "input") and self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if self.stack and self.stack[-1]:
            return
        # the page translates each text node by its words, without leading marks
        text = re.sub(r"^[^\w]+", "", " ".join(data.split()))
        if re.search("[A-Za-z]{2}", text):
            self.texts.add(text)


def help_html(hostnames=None):
    with patch.object(
        help_page, "render_centered_html", side_effect=lambda html, *a, **k: html
    ):
        return help_page.render_help(hostnames or {})


def texts_of(html):
    parser = _Texts()
    parser.feed(html)
    return parser.texts


class HelpTranslationTests(unittest.TestCase):
    def test_every_text_of_the_help_page_is_in_each_language(self):
        texts = texts_of(help_html())
        hint = texts_of(help_page.pyload_script_hint())
        self.assertEqual(3, len(hint))
        texts |= hint
        self.assertGreater(len(texts), 150)
        self.maxDiff = None
        for language, catalog in catalogs().items():
            missing = sorted(text for text in texts if text not in catalog)
            self.assertEqual([], missing, f"missing in {language}.json")

    def test_userscripts_that_need_a_site_are_listed_once_it_is_set_up(self):
        always = {"filecrypt", "hide", "keeplinks", "tolink"}
        for sites, extra in (
            ((), set()),
            (("al",), {"al"}),
            (("dj",), {"junkies"}),
            (("al", "he", "sj", "dj"), {"al", "he", "junkies"}),
        ):
            with self.subTest(sites=sites):
                html = help_html({site: f"{site}.invalid" for site in sites})
                links = re.findall(r'href="/captcha/(\w+)\.user\.js"', html)
                self.assertCountEqual(always | extra, links)
        self.assertCountEqual(SCRIPTS, links)

    def test_the_pyload_script_is_visible_and_can_be_copied(self):
        html = help_html()
        section = html[html.index('id="pyload-delete-script"') :]
        section = section[: section.index("<h3")]
        self.assertNotIn("<details", section)
        before = html[: html.index('id="pyload-delete-script"')]
        self.assertEqual(before.count("<details"), before.count("</details>"))
        self.assertIn('<code id="pyload-script">#!/bin/sh\n', section)
        self.assertIn('id="pyload-script-copy">Copy script</button>', section)
        self.assertIn('id="pyload-script-status" role="status"', section)
        self.assertIn('src="/static/help.js"', html)

    def test_only_the_default_anime_category_links_to_the_sonarr_help(self):
        anime, custom = 5070, 105070
        categories = {
            5000: {"name": "TV", "emoji": "x"},
            anime: {"name": "TV/Anime", "emoji": "x"},
            custom: {"name": "Mine", "emoji": "x", "base_type": anime},
        }
        with patch.object(categories_page, "render_form", side_effect=lambda _, h: h):
            html = categories_page.render_categories(
                categories=[],
                mirrors_by_category={},
                default_search_cats=[(c, categories[c]) for c in (5000, anime)],
                custom_search_cats=[(custom, categories[custom])],
                grouped_default_subcategories={},
                sorted_search_cats=list(categories.items()),
                sources_by_category={c: [] for c in categories},
                capabilities={5000: 5000, anime: anime, custom: anime},
                supported_categories_per_source={},
                hostnames=[],
            )
        links = re.findall(r'<a [^>]*href="/help#([\w-]+)">([^<]+)</a>', html)
        self.assertEqual(1, len(links))
        self.assertLess(html.index("TV/Anime (5070)"), html.index("/help#"))
        self.assertLess(html.index("/help#"), html.index("Custom (105070"))
        anchor, text = links[0]
        self.assertIn(f'id="{anchor}"', help_html())
        for language, catalog in catalogs().items():
            self.assertIn(text, catalog, f"missing in {language}.json")


if __name__ == "__main__":
    unittest.main()
