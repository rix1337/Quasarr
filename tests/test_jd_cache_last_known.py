# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import unittest
from unittest import mock

from quasarr.providers import jd_cache
from quasarr.providers.jd_cache import JDPackageCache


class _Device:
    def __init__(self, fail=False, error=None):
        self.fail = fail
        self.error = error or ConnectionError("JDownloader is gone")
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
                raise self.error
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
        lists = (
            cache.linkgrabber_packages,
            cache.linkgrabber_links,
            cache.downloader_packages,
            cache.downloader_links,
        )
        cache.remember()
        return lists

    def test_a_partly_failed_read_does_not_replace_the_last_known_state(self):
        known = self.read(JDPackageCache(_Device(), last_known=True))
        device = _Device()
        device.linkgrabber.query_packages.side_effect = None
        device.linkgrabber.query_packages.return_value = []
        device.downloads.query_packages.side_effect = ConnectionError("gone")
        self.read(JDPackageCache(device, last_known=True))
        self.assertEqual(known, self.read(JDPackageCache(None, last_known=True)))

    def test_fresh_reads_are_not_stale(self):
        cache = JDPackageCache(_Device(), last_known=True)
        lists = self.read(cache)
        self.assertFalse(cache.stale)
        self.assertEqual("downloads-query_packages", lists[2][0]["name"])

    def test_failed_reads_return_last_known_state(self):
        known = self.read(JDPackageCache(_Device(), last_known=True))
        cache = JDPackageCache(_Device(fail=True), last_known=True)
        self.assertEqual(known, self.read(cache))
        self.assertTrue(cache.stale)

    def test_failed_transport_reads_keep_the_last_known_state(self):
        known = self.read(JDPackageCache(_Device(), last_known=True))
        device = _Device()
        for section in (device.linkgrabber, device.downloads):
            for name in ("query_packages", "query_links"):
                getattr(section, name).side_effect = None
                getattr(section, name).return_value = False
        cache = JDPackageCache(device, last_known=True)
        self.assertEqual(known, self.read(cache))
        self.assertTrue(cache.stale)
        self.assertEqual(known, self.read(JDPackageCache(None, last_known=True)))

    def test_missing_device_uses_last_known_state_without_calls(self):
        known = self.read(JDPackageCache(_Device(), last_known=True))
        cache = JDPackageCache(None, last_known=True)
        self.assertTrue(cache.stale)
        self.assertEqual(known, self.read(cache))
        self.assertFalse(cache.is_collecting)

    def test_without_any_known_state_lists_are_empty(self):
        cache = JDPackageCache(None, last_known=True)
        self.assertEqual(([], [], [], []), self.read(cache))


class LegacyBehaviorTests(unittest.TestCase):
    """Without last_known the cache behaves exactly as before the native API."""

    def setUp(self):
        patcher = mock.patch.object(jd_cache, "_last_known", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_failed_transport_reads_are_not_taken_as_empty(self):
        device = _Device()
        device.downloads.query_packages.side_effect = None
        device.downloads.query_packages.return_value = False
        with self.assertRaises(TypeError):
            _ = JDPackageCache(device).downloader_packages

    def test_jdownloader_errors_give_empty_lists_and_never_stale(self):
        _ = JDPackageCache(_Device(), last_known=True).downloader_packages
        error = jd_cache.MYJDException("synthetic")
        cache = JDPackageCache(_Device(fail=True, error=error))
        self.assertEqual([], cache.downloader_packages)
        self.assertEqual([], cache.linkgrabber_links)
        self.assertFalse(cache.is_collecting)
        self.assertFalse(cache.stale)

    def test_other_errors_still_raise(self):
        cache = JDPackageCache(_Device(fail=True))
        with self.assertRaises(ConnectionError):
            _ = cache.downloader_packages

    def test_legacy_queue_waits_for_the_device_and_native_does_not(self):
        from quasarr.downloads import packages

        state = mock.Mock()
        state.values = {"device": None}
        state.get_db.return_value.retrieve_all_titles.return_value = []
        state.get_device.return_value = _Device()
        with mock.patch.object(
            packages, "JDPackageCache", wraps=JDPackageCache
        ) as cache:
            packages.collect_packages(state, auto_start=False)
            state.get_device.assert_called_once()
            self.assertEqual({}, cache.call_args.kwargs)
            state.get_device.reset_mock()
            packages.collect_packages(state, auto_start=False, last_known=True)
            state.get_device.assert_not_called()
            self.assertEqual({"last_known": True}, cache.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
