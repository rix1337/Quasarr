# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import unittest
from unittest import mock

from quasarr.providers import jd_cache
from quasarr.providers.jd_cache import JDPackageCache


class _Device:
    def __init__(self, fail=False):
        self.fail = fail
        self.linkgrabber = mock.Mock()
        self.downloads = mock.Mock()
        for section in (self.linkgrabber, self.downloads):
            for name in ("query_packages", "query_links"):
                getattr(section, name).side_effect = self._answer(section, name)
        self.linkgrabber.is_collecting.side_effect = self._answer(
            self.linkgrabber, "is_collecting"
        )

    def _answer(self, section, name):
        def answer(*args, **kwargs):
            if self.fail:
                raise ConnectionError("JDownloader is gone")
            if name == "is_collecting":
                return False
            kind = "grabber" if section is self.linkgrabber else "downloads"
            return [{"uuid": 1, "name": f"{kind}-{name}"}]

        return answer


class LastKnownStateTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(jd_cache, "_last_known", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, cache):
        return (
            cache.linkgrabber_packages,
            cache.linkgrabber_links,
            cache.downloader_packages,
            cache.downloader_links,
        )

    def test_fresh_reads_are_not_stale(self):
        cache = JDPackageCache(_Device())
        lists = self.read(cache)
        self.assertFalse(cache.stale)
        self.assertEqual("downloads-query_packages", lists[2][0]["name"])

    def test_failed_reads_return_last_known_state(self):
        known = self.read(JDPackageCache(_Device()))
        cache = JDPackageCache(_Device(fail=True))
        self.assertEqual(known, self.read(cache))
        self.assertTrue(cache.stale)

    def test_missing_device_uses_last_known_state_without_calls(self):
        known = self.read(JDPackageCache(_Device()))
        cache = JDPackageCache(None)
        self.assertTrue(cache.stale)
        self.assertEqual(known, self.read(cache))
        self.assertFalse(cache.is_collecting)

    def test_without_any_known_state_lists_are_empty(self):
        cache = JDPackageCache(None)
        self.assertEqual(([], [], [], []), self.read(cache))


if __name__ == "__main__":
    unittest.main()
