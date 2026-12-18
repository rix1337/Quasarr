import unittest
from types import SimpleNamespace
from unittest.mock import patch

from quasarr import downloads
from quasarr.search.sources.templates.al.download import Source


def shared_state():
    def config(section):
        if section == "Hostnames":
            return {"al": "source.invalid"}
        return {}

    return SimpleNamespace(
        values={
            "config": config,
            "external_address": "https://quasarr.invalid",
            "crypters_enabled": {},
        }
    )


class AlProtectedPackageTests(unittest.TestCase):
    def test_al_release_is_queued_as_protected_package(self):
        state = shared_state()

        with patch(
            "quasarr.search.sources.templates.al.download.is_browser_solver_available",
            return_value=True,
        ):
            result = Source().get_download_links(
                state,
                "https://www.source.invalid/media/example",
                ["rapidgator"],
                "Example.S01E03.German.1080p-GRP",
                "7",
            )

        self.assertEqual(
            {
                "links": [["https://www.source.invalid/media/example", "al"]],
                "protected": True,
                "password": "www.source.invalid",
                "title": "Example.S01E03.German.1080p-GRP",
                "source_data": {
                    "hostname": "source.invalid",
                    "release_id": 7,
                    "episode": 3,
                },
            },
            result,
        )

    def test_al_feed_release_defaults_to_release_one(self):
        state = shared_state()

        with patch(
            "quasarr.search.sources.templates.al.download.is_browser_solver_available",
            return_value=True,
        ):
            result = Source().get_download_links(
                state,
                "https://www.source.invalid/media/example",
                [],
                "Example Movie 2024 German 1080p",
                "",
            )

        self.assertEqual(1, result["source_data"]["release_id"])
        self.assertIsNone(result["source_data"]["episode"])

    def test_al_requires_browser_solver_companion(self):
        state = shared_state()

        with patch(
            "quasarr.search.sources.templates.al.download.is_browser_solver_available",
            return_value=False,
        ):
            result = Source().get_download_links(
                state,
                "https://www.source.invalid/media/example",
                [],
                "Example.S01E01.GRP",
                "1",
            )

        self.assertEqual({}, result)

    def test_process_links_stores_al_source_data(self):
        state = shared_state()
        source_result = {
            "links": [["https://www.source.invalid/media/example", "al"]],
            "protected": True,
            "password": "www.source.invalid",
            "title": "Example.S01E03.German.1080p-GRP",
            "source_data": {
                "hostname": "source.invalid",
                "release_id": 7,
                "episode": 3,
            },
        }

        with (
            patch.object(
                downloads,
                "filter_offline_links",
                side_effect=lambda links, **_: links,
            ),
            patch.object(downloads, "send_tracked_notification", return_value={}),
            patch.object(downloads, "store_protected_links") as store_protected,
        ):
            result = downloads.process_links(
                state,
                source_result,
                "Example.S01E03.German.1080p-GRP",
                "",
                "Quasarr_tv_0123456789abcdef0123456789abcdef",
                None,
                "https://www.source.invalid/media/example",
                1024,
                "AL",
                source_key="al",
            )

        self.assertTrue(result["success"])
        self.assertEqual(
            source_result["source_data"],
            store_protected.call_args.kwargs["source_data"],
        )
        self.assertEqual("al", store_protected.call_args.kwargs["source"])


if __name__ == "__main__":
    unittest.main()
