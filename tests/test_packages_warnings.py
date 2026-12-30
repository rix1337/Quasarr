# -*- coding: utf-8 -*-

import unittest

from quasarr.web.packages import render_packages, render_packages_content


class PackagesWarningTests(unittest.TestCase):
    def test_an_unavailable_downloader_is_reported(self):
        for name, label in (
            ("jdownloader", "JDownloader"),
            ("haul", "Haul"),
            ("pyload", "pyLoad"),
        ):
            data = {"unavailable_backends": [name]}
            for page in (render_packages_content(data), render_packages(data, None)):
                self.assertIn(f"{label} unavailable", page)
                self.assertNotIn('class="empty-message"', page)
        self.assertIn('class="empty-message"', render_packages_content({}))


if __name__ == "__main__":
    unittest.main()
