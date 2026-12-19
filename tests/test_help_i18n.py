"""Every text of the Help page has a catalog entry in each language."""

import re
import unittest
from html.parser import HTMLParser

from test_sites_i18n import catalogs

from quasarr.web import help as help_page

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


def help_texts():
    captured = {}
    original = help_page.render_centered_html
    help_page.render_centered_html = lambda html, *a, **k: captured.setdefault(
        "html", html
    )
    try:
        help_page.render_help()
    finally:
        help_page.render_centered_html = original
    parser = _Texts()
    parser.feed(captured["html"])
    return parser.texts


class HelpTranslationTests(unittest.TestCase):
    def test_every_text_of_the_help_page_is_in_each_language(self):
        texts = help_texts()
        self.assertGreater(len(texts), 150)
        self.maxDiff = None
        for language, catalog in catalogs().items():
            missing = sorted(text for text in texts if text not in catalog)
            self.assertEqual([], missing, f"missing in {language}.json")


if __name__ == "__main__":
    unittest.main()
