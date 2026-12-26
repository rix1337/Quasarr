# -*- coding: utf-8 -*-

import unittest
from unittest.mock import patch

from bottle import Bottle

from quasarr.api import packages as packages_api
from quasarr.web.packages import render_packages, render_packages_content


class PackagesWarningTests(unittest.TestCase):
    def assert_warnings(self, selected, unavailable, expected):
        data = {"unavailable_backends": unavailable}
        for page in (
            render_packages_content(data, backend=selected),
            render_packages(data, None, backend=selected),
        ):
            for label in ("JDownloader", "Haul", "pyLoad"):
                self.assertEqual(f"{label} unavailable" in page, label in expected)
            self.assertEqual('class="empty-message"' in page, not expected)

    def test_unselected_jdownloader_is_not_reported(self):
        self.assert_warnings("haul", ["jdownloader"], [])
        self.assert_warnings("pyload", ["jdownloader"], [])

    def test_selected_downloader_is_reported(self):
        self.assert_warnings("jdownloader", ["jdownloader"], ["JDownloader"])
        self.assert_warnings("haul", ["jdownloader", "haul"], ["Haul"])

    def test_unselected_downloader_holding_jobs_is_reported(self):
        self.assert_warnings("jdownloader", ["haul", "pyload"], ["Haul", "pyLoad"])

    def test_page_and_refresh_pass_the_selected_downloader(self):
        app = Bottle()
        packages_api.setup_packages_routes(app)
        callbacks = {route.rule: route.callback for route in app.routes}
        data = {"unavailable_backends": ["jdownloader"]}
        with (
            patch.object(packages_api, "_downloads", return_value=data),
            patch.object(packages_api, "_pyload_ids", return_value=set()),
            patch.object(packages_api, "selected_backend", return_value="haul"),
        ):
            page = callbacks["/packages"]()
            refresh = callbacks["/api/packages/content"]()
        self.assertNotIn("JDownloader unavailable", page)
        self.assertNotIn("JDownloader unavailable", refresh)


if __name__ == "__main__":
    unittest.main()
