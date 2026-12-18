# -*- coding: utf-8 -*-

import base64
import json
import unittest
from unittest.mock import MagicMock, patch

from quasarr.search.sources.templates.nx import download as nx_download


class NxDownloadTests(unittest.TestCase):
    def test_release_api_needs_no_login_or_session(self):
        token = base64.urlsafe_b64encode(
            json.dumps({"slug": "synthetic-hash"}).encode()
        ).decode()
        response = MagicMock(status_code=200)
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "links": [
                {
                    "hoster": "filer.net",
                    "isOffline": False,
                    "downloadToken": token,
                }
            ]
        }
        shared_state = MagicMock()
        shared_state.values = {
            "user_agent": "UA/1.0",
            "config": lambda section: {"nx": "nx.invalid"},
        }
        with patch.object(nx_download.requests, "get", return_value=response) as get:
            result = nx_download.Source().get_download_links(
                shared_state,
                "https://nx.invalid/release/synthetic-slug",
                ["filer"],
                "Synthetic.Release",
                "password",
            )

        get.assert_called_once()
        self.assertEqual(
            "https://nx.invalid/api/releases/synthetic-slug",
            get.call_args.args[0],
        )
        self.assertEqual(
            {"links": [["https://filer.net/get/synthetic-hash", "filer"]]},
            result,
        )


if __name__ == "__main__":
    unittest.main()
