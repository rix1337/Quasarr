# -*- coding: utf-8 -*-

import unittest
from unittest.mock import patch

from quasarr.downloads.packages.jd_status import (
    _group_links,
    get_links_comment,
    get_links_status,
    is_not_downloadable,
)
from quasarr.providers.jd_cache import JDPackageCache

PACKAGE = {"uuid": 1, "name": "Synthetic.Release.Example"}


def make_link(
    uuid, url, availability="ONLINE", status="", finished=False, status_icon=""
):
    return {
        "uuid": uuid,
        "packageUUID": 1,
        "name": f"file-{uuid}.mkv",
        "url": url,
        "availability": availability,
        "status": status,
        "finished": finished,
        "statusIconKey": status_icon,
    }


class PackageGroupingTests(unittest.TestCase):
    def test_interleaved_packages_match_full_scan(self):
        links = [
            dict(
                make_link(1, "https://a.invalid/f", availability="OFFLINE"),
                comment="first",
            ),
            dict(
                make_link(2, "https://b.invalid/f"), packageUUID=2, name="example.zip"
            ),
            dict(make_link(3, "https://c.invalid/f"), comment="last"),
        ]
        groups = _group_links(links)
        self.assertEqual([link["uuid"] for link in groups[1]], [1, 3])
        packages = [{"uuid": key} for key in (1, 2, 3, None)]
        for package in packages:
            selected = groups.get(package["uuid"], ())
            self.assertEqual(
                get_links_comment(package, selected), get_links_comment(package, links)
            )
            self.assertEqual(
                get_links_status(package, selected), get_links_status(package, links)
            )
        for success in (True, False):
            with patch.object(
                JDPackageCache,
                "_bulk_detect_archives",
                side_effect=[(set(), success), (set(), success)],
            ):
                expected = JDPackageCache(None).detect_all_archives(packages, links)
                actual = JDPackageCache(None).detect_all_archives(
                    packages, links, grouped_links=groups
                )
                self.assertEqual(actual, expected)
                self.assertEqual(actual, {2} if success else {1, 2, 3})


class IsNotDownloadableTests(unittest.TestCase):
    def test_matches_status_case_insensitively(self):
        self.assertTrue(is_not_downloadable("Not downloadable!"))
        self.assertTrue(is_not_downloadable("NOT DOWNLOADABLE! (Premium needed)"))

    def test_ignores_other_or_missing_status(self):
        self.assertFalse(is_not_downloadable("Extraction OK"))
        self.assertFalse(is_not_downloadable(""))
        self.assertFalse(is_not_downloadable(None))


class GetLinksStatusNotDownloadableTests(unittest.TestCase):
    def test_all_mirrors_not_downloadable_sets_error(self):
        links = [
            make_link(11, "http://mirror-a.invalid/f1", status="Not downloadable!"),
            make_link(12, "http://mirror-a.invalid/f2", status="Not downloadable!"),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertEqual(result["error"], "Links not downloadable for all mirrors")
        self.assertFalse(result["all_finished"])

    def test_not_downloadable_mirror_does_not_count_as_online(self):
        links = [
            make_link(11, "http://mirror-a.invalid/f1", availability="OFFLINE"),
            make_link(21, "http://mirror-b.invalid/f1", status="Not downloadable!"),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertIn("for all mirrors", result["error"])
        self.assertEqual(result["offline_mirror_linkids"], [])

    def test_online_mirror_suppresses_not_downloadable_error(self):
        links = [
            make_link(11, "http://mirror-a.invalid/f1", finished=True),
            make_link(21, "http://mirror-b.invalid/f1", status="Not downloadable!"),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertIsNone(result["error"])
        self.assertFalse(result["all_finished"])
        # A not-downloadable link keeps availability "online", so it must be
        # queued for removal by id (not via the offline-only cleanup), otherwise
        # it lingers and keeps the package from ever finishing.
        self.assertEqual(result["not_downloadable_linkids"], [21])
        self.assertEqual(result["offline_mirror_linkids"], [])

    def test_offline_links_collected_for_cleanup_with_online_mirror(self):
        links = [
            make_link(11, "http://mirror-a.invalid/f1", finished=True),
            make_link(21, "http://mirror-b.invalid/f1", availability="OFFLINE"),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertIsNone(result["error"])
        self.assertEqual(result["offline_mirror_linkids"], [21])
        self.assertEqual(result["not_downloadable_linkids"], [])

    def test_download_list_mirror_healthy_without_availability(self):
        # Links already in JD's download list have no "availability" field. A
        # healthy mirror there (empty availability) must still count as online so
        # a not-downloadable sibling is collected for removal instead of taking
        # the all-mirrors error path.
        links = [
            make_link(11, "http://mirror-a.invalid/f1", availability="", finished=True),
            make_link(
                21,
                "http://mirror-b.invalid/f1",
                availability="",
                status="Not downloadable!",
            ),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertIsNone(result["error"])
        self.assertEqual(result["not_downloadable_linkids"], [21])
        self.assertEqual(result["offline_mirror_linkids"], [])

    def test_file_error_link_removed_when_mirror_healthy(self):
        # In the download list, JD reports a dead link via statusIconKey "false"
        # (no "availability"/offline). With a healthy mirror it must be removed,
        # not fail the whole package.
        links = [
            make_link(11, "http://mirror-a.invalid/f1", availability="", finished=True),
            make_link(
                21, "http://mirror-b.invalid/f1", availability="", status_icon="false"
            ),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertIsNone(result["error"])
        self.assertEqual(result["file_error_linkids"], [21])

    def test_file_error_link_fails_package_without_mirror(self):
        # Only mirror has a file error -> no healthy fallback -> package fails.
        links = [
            make_link(
                11, "http://mirror-a.invalid/f1", availability="", status_icon="false"
            ),
        ]

        result = get_links_status(PACKAGE, links)

        self.assertEqual(result["error"], "File error in package")
        self.assertEqual(result["file_error_linkids"], [])


if __name__ == "__main__":
    unittest.main()
