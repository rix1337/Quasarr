"""Parallel grabs of one release around a pending removal or a downloader switch."""

import tempfile
import threading
import unittest
from unittest.mock import patch

from test_haul_backend import _CONFIG, _ID, _LINK, _TITLE, _Haul
from test_pyload_backend import _KEY, _Pyload

from quasarr.downloads.backends import backend_for, haul, pyload, pyload_http, submit
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.haul import HaulBackend
from quasarr.downloads.backends.jdownloader import JDownloaderBackend
from quasarr.downloads.backends.pyload import PyloadBackend
from quasarr.providers import shared_state
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

_REQUEST = DownloadRequest(_ID, _TITLE, (_LINK,), "", "")
_BACKENDS = {"haul": (haul, HaulBackend), "pyload": (pyload, PyloadBackend)}


class SubmitRaceTests(unittest.TestCase):
    def prepare(self, selected):
        self.enterContext(
            patch.object(
                shared_state, "values", {"database": DataBase, "config": Config}
            )
        )
        self.enterContext(patch.object(shared_state, "lock", threading.Lock()))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Config("Downloader")
        self.config.save_many(
            {
                "backend": selected,
                **{"haul_" + key: value for key, value in _CONFIG.items()},
                "pyload_url": "http://pyload.invalid:8000",
                "pyload_token": _KEY,
                "pyload_done_dir": "/downloads",
                "pyload_import_root": "/imports",
            }
        )
        self.haul, self.pyload = _Haul(), _Pyload()

        # Both modules share one requests module, so route by server.
        def request(method, url, **kwargs):
            server = self.pyload if "pyload.invalid" in url else self.haul
            return server.request(method, url, **kwargs)

        self.enterContext(patch.object(pyload_http.requests, "request", request))
        self.enterContext(patch.object(pyload_http, "READ_TTL_SECONDS", 0))
        self.enterContext(patch.object(pyload_http, "_reads", {}))

    def job(self, name):
        rows = _BACKENDS[name][0].jobs(shared_state, _ID)
        return rows[0] if rows else None

    def native_count(self, name):
        if name == "haul":
            return len(self.haul.collector) + len(self.haul.packages)
        return len(self.pyload.packages)

    def pend_removal(self, name, delete_files=False):
        """Leave a removal behind that the server was unreachable for."""
        self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
        self.haul.package_readable = False
        self.pyload.outcomes = {"deletePackages": [429]}
        self.assertFalse(
            backend_for(shared_state, name).remove(_ID, delete_files=delete_files)
        )
        self.haul.package_readable = True
        self.assertTrue(self.job(name)["state"].startswith("removing_"))

    def before_retry(self, name, action):
        """Run `action` between reading the pending job and retrying its removal."""
        backend = _BACKENDS[name][1]
        original, ran = backend.retry_removal, []

        def retry(instance, job):
            if not ran:
                ran.append(job["nonce"])
                action()
            return original(instance, job)

        self.enterContext(patch.object(backend, "retry_removal", retry))
        return ran

    def test_retry_spares_a_grab_that_replaced_the_pending_job(self):
        for name in _BACKENDS:
            with self.subTest(name):
                self.prepare(name)
                self.pend_removal(name)
                parallel = []

                def grab(name=name, parallel=parallel):
                    self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                    parallel.append(self.job(name)["nonce"])

                ran = self.before_retry(name, grab)
                self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                self.assertNotEqual(ran, parallel)
                self.assertEqual(parallel, [self.job(name)["nonce"]])
                self.assertEqual("attached", self.job(name)["state"])
                self.assertEqual(1, self.native_count(name))

    def test_retry_spares_a_grab_on_the_newly_selected_downloader(self):
        for old, new in (("haul", "pyload"), ("pyload", "haul")):
            with self.subTest(old):
                self.prepare(old)
                self.pend_removal(old)

                def switch_and_grab(new=new):
                    self.config.save("backend", new)
                    submit(shared_state, _REQUEST)

                self.before_retry(old, switch_and_grab)
                self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                self.assertIsNone(self.job(old))
                self.assertEqual("attached", self.job(new)["state"])
                self.assertEqual(0, self.native_count(old))
                self.assertEqual(1, self.native_count(new))

    def test_unfinished_removal_still_rejects_the_grab(self):
        for name in _BACKENDS:
            with self.subTest(name):
                self.prepare(name)
                self.pend_removal(name, delete_files=True)
                nonce = self.job(name)["nonce"]
                self.haul.package_readable = False
                self.pyload.outcomes = {"deletePackages": [429]}
                self.assertEqual("rejected", submit(shared_state, _REQUEST).status)
                self.assertEqual(nonce, self.job(name)["nonce"])
                self.assertTrue(self.job(name)["delete_files"])

    def test_explicit_removal_spares_a_job_that_came_while_it_waited(self):
        for name, (module, _) in _BACKENDS.items():
            with self.subTest(name):
                self.prepare(name)
                self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                old = self.job(name)["nonce"]
                store = getattr(module, f"{name}_store")
                lock, ran = store.cleanup_lock, []

                class ReplacedWhileWaiting:
                    def __enter__(self, lock=lock, ran=ran, name=name):
                        if not ran:
                            ran.append(True)
                            backend_for(shared_state, name).remove(_ID)
                            submit(shared_state, _REQUEST)
                        return lock.__enter__()

                    def __exit__(self, *exc, lock=lock):
                        return lock.__exit__(*exc)

                with patch.object(store, "cleanup_lock", ReplacedWhileWaiting()):
                    self.assertFalse(backend_for(shared_state, name).remove(_ID))
                self.assertNotEqual(old, self.job(name)["nonce"])
                self.assertEqual("attached", self.job(name)["state"])
                self.assertEqual(1, self.native_count(name))

    def before_claim(self, name, action):
        """Run `action` after the network check, right before the selection lock."""
        backend = _BACKENDS[name][1]
        check = "_preflight" if name == "haul" else "_current_health"
        original, ran = getattr(backend, check), []

        def checked(instance):
            result = original(instance)
            if not ran:
                ran.append(True)
                action()
            return result

        self.enterContext(patch.object(backend, check, checked))

    def test_claim_sees_a_job_from_before_a_switch(self):
        for first, second in (("haul", "pyload"), ("pyload", "haul")):
            with self.subTest(second):
                self.prepare(second)

                def grab_elsewhere_and_switch_back(first=first, second=second):
                    self.config.save("backend", first)
                    self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                    self.config.save("backend", second)

                self.before_claim(second, grab_elsewhere_and_switch_back)
                self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                self.assertIsNone(self.job(second))
                self.assertEqual("attached", self.job(first)["state"])
                self.assertEqual(0, self.native_count(second))
                self.assertEqual(1, self.native_count(first))

    def test_claim_waits_for_a_removal_on_another_downloader(self):
        for first, second in (("haul", "pyload"), ("pyload", "haul")):
            with self.subTest(second):
                self.prepare(second)

                def leave_removal(first=first, second=second):
                    self.config.save("backend", first)
                    self.pend_removal(first)
                    self.config.save("backend", second)

                self.before_claim(second, leave_removal)
                self.assertEqual("rejected", submit(shared_state, _REQUEST).status)
                self.assertIsNone(self.job(second))
                self.assertEqual(0, self.native_count(second))

    def test_jdownloader_gets_nothing_that_a_parallel_grab_already_placed(self):
        for name in _BACKENDS:
            with self.subTest(name):
                self.prepare(name)
                self.pend_removal(name)

                def grab_and_switch():
                    submit(shared_state, _REQUEST)
                    self.config.save("backend", "jdownloader")

                self.before_retry(name, grab_and_switch)
                with patch.object(
                    JDownloaderBackend, "submit", side_effect=AssertionError
                ):
                    self.assertEqual("accepted", submit(shared_state, _REQUEST).status)
                self.assertEqual("attached", self.job(name)["state"])
                self.assertEqual(1, self.native_count(name))


if __name__ == "__main__":
    unittest.main()
