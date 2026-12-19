# -*- coding: utf-8 -*-
"""BY download pages embed their hoster buttons as iframes."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from quasarr.search.sources.templates.by import download as by_download

HOST = "source.invalid"
RELEASE = f"https://{HOST}/category/HD/Synthetic-Title-2026-123.html"
CONTAINER = "https://filecrypt.cc/Container/SYNTHETIC.html"


def _page(text):
    response = MagicMock(text=text, status_code=200)
    response.raise_for_status.return_value = None
    return response


def _button(hoster):
    return (
        f'<a href="https://{HOST}/go.php?hash=abc" class="loadbutton">'
        f"<img src='/widgets/favicons/{hoster}.ico' title='{hoster}' /> {hoster}</a>"
    )


class BYDownloadTests(unittest.TestCase):
    def _links(self, iframe_src, mirrors):
        pages = {
            RELEASE: _page(
                f'<iframe src="//{HOST}/topcover/top.php"></iframe>'
                f'<iframe src="{iframe_src}"></iframe>'
            ),
            f"https://{HOST}/widgets/button.php?rg": _page(_button("rapidgator.net")),
        }
        redirect = MagicMock(status_code=302, headers={"Location": CONTAINER})
        state = SimpleNamespace(
            values={"config": lambda _section: {"by": HOST}, "user_agent": "UA"}
        )

        def get(url, **_kwargs):
            return pages.get(url, _page(""))

        with (
            patch.object(by_download.requests, "get", side_effect=get),
            patch.object(by_download.requests.Session, "get", return_value=redirect),
        ):
            return by_download.Source().get_download_links(
                state, RELEASE, mirrors, "Synthetic.Title", ""
            )["links"]

    def test_relative_hoster_iframes_are_followed(self):
        # Quasarr#542: BY switched to relative iframe sources
        links = self._links("/widgets/button.php?rg", ["rapidgator"])
        self.assertEqual([[CONTAINER, "filecrypt"]], links)

    def test_absolute_hoster_iframes_still_work(self):
        links = self._links(f"https://{HOST}/widgets/button.php?rg", ["rapidgator"])
        self.assertEqual([[CONTAINER, "filecrypt"]], links)

    def test_mirror_filter_still_applies(self):
        self.assertEqual([], self._links("/widgets/button.php?rg", ["ddownload"]))


if __name__ == "__main__":
    unittest.main()
