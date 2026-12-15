import re
import unittest

from quasarr.web.layout import render_layout, versioned_static
from quasarr.web.login import render_login


class StaticVersioningTests(unittest.TestCase):
    def test_static_references_carry_the_release(self):
        html = versioned_static(
            '<script src="/static/history.js"></script>'
            "<img src='/static/images/logo.webp'>"
            '<a href="/statistics">x</a>',
            "7.0.3",
        )
        self.assertIn('src="/static/history.js?v=7.0.3"', html)
        self.assertIn("src='/static/images/logo.webp?v=7.0.3'", html)
        self.assertIn('href="/statistics"', html)

    def test_rendered_pages_have_no_unversioned_assets(self):
        pages = [
            render_login("/", None, "7.0.3"),
            render_layout(
                '<script src="/static/history.js"></script>',
                "",
                api_key="key",
                token="token",
                path="/",
                version="7.0.3",
                helper_active=False,
            ),
        ]
        for page in pages:
            refs = re.findall(r"""(?:src|href)=["'](/static/[^"']+)""", page)
            self.assertTrue(refs)
            self.assertTrue(all(ref.endswith("?v=7.0.3") for ref in refs), refs)


if __name__ == "__main__":
    unittest.main()
