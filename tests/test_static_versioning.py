import re
import unittest
from unittest.mock import patch

from quasarr.web.layout import render_layout, versioned_static
from quasarr.web.login import render_login
from quasarr.web.sites import render_site_page, render_sites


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

    def test_sites_pages_load_every_script_they_use_with_the_release(self):
        with (
            patch(
                "quasarr.providers.html_templates.Config",
                return_value={"key": "key"},
            ),
            patch(
                "quasarr.providers.html_templates.is_auth_enabled", return_value=False
            ),
        ):
            pages = {
                "sites": render_sites({"onboarding": False}),
                "site": render_site_page({"onboarding": False, "key": "AB"}),
            }
        for name, page in pages.items():
            refs = re.findall(r"""(?:src|href)=["'](/static/[^"']+)""", page)
            self.assertTrue(all("?v=" in ref for ref in refs), (name, refs))
            self.assertIn("/static/sites-common.js?v=", " ".join(refs))
        self.assertIn("/static/site-page.js?v=", pages["site"])
        self.assertIn("/static/sites.js?v=", pages["sites"])


class FooterLinkTests(unittest.TestCase):
    def test_version_opens_its_release_and_the_heart_the_sponsors_page(self):
        page = render_layout(
            "",
            "",
            api_key="key",
            token="token",
            path="/",
            version="7.0.3",
            helper_active=True,
        )
        self.assertIn(
            'href="https://github.com/rix1337/Quasarr/releases/tag/v.7.0.3"', page
        )
        self.assertIn(">Quasarr v7.0.3</a>", page)
        self.assertIn('href="https://github.com/sponsors/rix1337"', page)


if __name__ == "__main__":
    unittest.main()
