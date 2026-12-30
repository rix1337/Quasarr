# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import unittest
from unittest import mock

from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.providers import jd_cache, shared_state
from quasarr.providers.jd_cache import JDPackageCache


class _Device:
    def __init__(self, fail=False, error=None):
        self.fail = fail
        self.error = error or ConnectionError("JDownloader is gone")
        self.linkgrabber = mock.Mock()
        self.downloads = mock.Mock()
        self.extraction = mock.Mock()
        self.extraction.get_archive_info.return_value = []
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

    def test_nothing_more_is_read_after_the_first_failure(self):
        backend = JDownloaderBackend(mock.Mock(values={"device": _Device()}))
        known = backend.snapshot(advance=True, last_known=True)
        for failure in (False, ConnectionError("gone")):
            device = _Device()
            device.linkgrabber.query_packages.side_effect = [failure]
            backend = JDownloaderBackend(mock.Mock(values={"device": device}))
            snapshot = backend.snapshot(advance=True, last_known=True)
            self.assertFalse(snapshot.available)
            self.assertEqual(len(known.records), len(snapshot.records))
            device.linkgrabber.query_packages.assert_called_once()
            device.linkgrabber.query_links.assert_not_called()
            device.linkgrabber.is_collecting.assert_not_called()
            device.downloads.query_packages.assert_not_called()
            device.downloads.query_links.assert_not_called()
            device.extraction.get_archive_info.assert_not_called()

    def test_the_first_poll_after_an_outage_reads_everything_again(self):
        device = _Device(fail=True)
        backend = JDownloaderBackend(mock.Mock(values={"device": device}))
        self.assertFalse(backend.snapshot(last_known=True).available)
        device.fail = False
        snapshot = backend.snapshot(last_known=True)
        self.assertTrue(snapshot.available)
        self.assertEqual(2, len(snapshot.records))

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

    def test_a_failed_read_does_not_stop_the_other_reads(self):
        device = _Device()
        device.linkgrabber.query_packages.side_effect = jd_cache.MYJDException("gone")
        cache = JDPackageCache(device)
        self.assertEqual([], cache.linkgrabber_packages)
        self.assertEqual(1, len(cache.downloader_packages))
        device.downloads.query_packages.assert_called_once()

    def test_other_errors_still_raise(self):
        cache = JDPackageCache(_Device(fail=True))
        with self.assertRaises(ConnectionError):
            _ = cache.downloader_packages

    def test_legacy_queue_waits_for_the_device_and_native_does_not(self):
        with (
            mock.patch.object(shared_state, "values", {"device": False}),
            mock.patch.object(
                shared_state, "get_device", return_value=_Device()
            ) as get_device,
        ):
            backend = JDownloaderBackend(shared_state)
            self.assertTrue(backend.snapshot(advance=False).available)
            get_device.assert_called_once()
            get_device.reset_mock()
            snapshot = backend.snapshot(advance=False, last_known=True)
            get_device.assert_not_called()
            self.assertFalse(snapshot.available)

    def test_a_partial_read_is_answered_from_the_last_complete_one(self):
        device = _Device()
        state = mock.Mock(values={"device": device})
        backend = JDownloaderBackend(state)
        known = backend.snapshot(advance=False, last_known=True)
        device.linkgrabber.query_packages.side_effect = lambda: []
        device.downloads.query_links.side_effect = ConnectionError("gone")
        device.linkgrabber.move_to_downloadlist.reset_mock()
        snapshot = backend.snapshot(advance=True, last_known=True)
        self.assertFalse(snapshot.available)
        self.assertEqual(len(known.records), len(snapshot.records))
        device.linkgrabber.move_to_downloadlist.assert_not_called()


if __name__ == "__main__":
    unittest.main()
