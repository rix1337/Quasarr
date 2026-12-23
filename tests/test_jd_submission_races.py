"""One release goes to one downloader while JDownloader is getting its links."""

import json
import multiprocessing
import threading
import unittest
from unittest.mock import Mock, patch

import test_downloader_submit_races as races
from test_haul_backend import _ID

from quasarr.downloads import package_id_exists
from quasarr.downloads.backends import (
    backend_for,
    contains,
    existing_submission,
    haul,
    jd_connection,
    jd_submissions,
    mixed_mode,
    owner_for_delete,
    submit,
)
from quasarr.downloads.backends.contract import DownloadRequest
from quasarr.downloads.backends.job_store import selection_lock
from quasarr.downloads.packages import delete_package
from quasarr.providers import shared_state
from quasarr.providers.myjd_api import RequestTimeoutException
from quasarr.storage.sqlite_database import DataBase

_REQUEST = races._REQUEST
_OTHER = DownloadRequest("Quasarr_tv_" + "e" * 32, "Other.Release", _REQUEST.urls)
_SERVERS = ("haul", "pyload")


def _read_in_worker(values, connection):
    shared_state.set_state(values, None)
    found = jd_submissions.existing(shared_state, _ID)
    connection.send(found.status if found is not None else None)


class JDSubmissionRaceTests(unittest.TestCase):
    before_claim = races.SubmitRaceTests.before_claim
    native_count = races.SubmitRaceTests.native_count
    job = races.SubmitRaceTests.job

    def prepare(self, selected="jdownloader"):
        races.SubmitRaceTests.prepare(self, selected)
        self.device = Mock()
        self.add_links = self.device.linkgrabber.add_links
        self.add_links.return_value = {"id": 1}
        for section in (self.device.linkgrabber, self.device.downloads):
            section.query_packages.return_value = []
            section.query_links.return_value = []
        shared_state.update("device", self.device)
        for name, value in (
            ("check_device", lambda device: device is self.device),
            ("connect_device", self.reconnect),
        ):
            self.enterContext(patch.object(jd_connection, name, value))

    def reconnect(self):
        shared_state.update("device", self.device)
        return True

    def remove(self, name):
        return backend_for(shared_state, name).remove(_ID)

    def grab(self, request=_REQUEST):
        return submit(shared_state, request).status

    def during_send(self, action, answer=None):
        """Run `action` in another thread while JDownloader gets the links."""
        results = []

        def send(**_):
            if not results:
                thread = threading.Thread(target=lambda: results.append(action()))
                thread.start()
                thread.join(20)
                self.assertFalse(thread.is_alive(), "blocked by the open request")
            if isinstance(answer, Exception):
                raise answer
            return {"id": 1} if answer is None else answer

        self.add_links.side_effect = send
        return results

    def test_switch_during_the_send_does_not_submit_the_release_twice(self):
        for name in _SERVERS:
            with self.subTest(name):
                self.prepare()

                def switch_and_grab(name=name):
                    with selection_lock:
                        self.config.save("backend", name)
                    return self.grab(), self.grab(_OTHER)

                others = self.during_send(switch_and_grab)
                self.assertEqual("accepted", self.grab())
                # The switch and the unrelated release went through meanwhile.
                self.assertEqual([("unavailable", "accepted")], others)
                self.assertIsNone(self.job(name))
                self.assertEqual(1, self.native_count(name))
                self.add_links.assert_called_once()

    def test_claim_sees_links_that_jdownloader_accepted_during_the_check(self):
        for name in _SERVERS:
            with self.subTest(name):
                self.prepare(name)

                def grab_in_jd_and_switch_back(name=name):
                    self.config.save("backend", "jdownloader")
                    self.assertEqual("accepted", self.grab())
                    self.config.save("backend", name)

                self.before_claim(name, grab_in_jd_and_switch_back)
                self.assertEqual("accepted", self.grab())
                self.assertEqual(0, self.native_count(name))
                self.add_links.assert_called_once()

    def test_two_grabs_in_jdownloader_send_the_links_once(self):
        self.prepare()
        others = self.during_send(self.grab)
        self.assertEqual("accepted", self.grab())
        self.assertEqual(["unavailable"], others)
        self.add_links.assert_called_once()

    def test_failed_send_frees_the_release_for_the_next_downloader(self):
        for answer in (RequestTimeoutException("fixture"), False, ValueError("x")):
            with self.subTest(answer=answer):
                self.prepare()
                self.during_send(
                    lambda: self.config.save("backend", "haul"), answer=answer
                )
                if isinstance(answer, ValueError):
                    with self.assertRaises(ValueError):
                        self.grab()
                else:
                    self.assertEqual("unavailable", self.grab())
                self.assertEqual("accepted", self.grab())
                self.assertEqual(1, self.native_count("haul"))

    def test_retry_sends_nothing_once_another_downloader_has_the_release(self):
        self.prepare()
        self.add_links.side_effect = RequestTimeoutException("fixture")

        def grab_elsewhere_while_reconnecting():
            self.config.save("backend", "haul")
            self.assertEqual("accepted", self.grab())
            self.config.save("backend", "jdownloader")
            return self.reconnect()

        with patch.object(
            jd_connection, "connect_device", grab_elsewhere_while_reconnecting
        ):
            self.assertEqual("accepted", self.grab())
        self.add_links.assert_called_once()
        self.assertEqual(1, self.native_count("haul"))

    def test_later_grab_is_sent_again_after_a_removal_in_jdownloader_itself(self):
        self.prepare()
        self.assertEqual("accepted", self.grab())
        self.assertEqual("accepted", self.grab())
        self.assertEqual(2, self.add_links.call_count)
        self.config.save("backend", "haul")
        self.assertEqual("accepted", self.grab())
        self.assertEqual(1, self.native_count("haul"))

    def test_reservation_of_a_dead_worker_expires(self):
        self.prepare()
        with patch.object(jd_submissions, "time") as clock:
            clock.monotonic.return_value = 0
            nonce = jd_submissions.reserve(shared_state, _ID)
            self.assertIsNotNone(existing_submission(shared_state, _ID))
            clock.monotonic.return_value = jd_submissions.TIMEOUT + 1
            self.assertIsNone(existing_submission(shared_state, _ID))
            # Its late answer must not touch the reservation of a later grab.
            jd_submissions.reserve(shared_state, _ID)
            jd_submissions.settle(shared_state, _ID, nonce, False)
            self.assertIsNotNone(existing_submission(shared_state, _ID))

    def test_reservation_is_visible_in_another_worker_process(self):
        context = multiprocessing.get_context("spawn")
        with context.Manager() as manager:
            values = manager.dict()
            with patch.object(shared_state, "values", values):
                jd_submissions.reserve(shared_state, _ID)
            here, there = context.Pipe()
            worker = context.Process(target=_read_in_worker, args=(values, there))
            worker.start()
            self.assertTrue(here.poll(30))
            self.assertEqual("unavailable", here.recv())
            worker.join(30)

    def test_old_receipt_does_not_hide_links_jdownloader_may_have(self):
        for answer in (RequestTimeoutException("fixture"), False, None):
            with self.subTest(answer=answer):
                self.prepare("haul")
                self.assertEqual("accepted", self.grab())
                self.assertTrue(self.remove("haul"))
                self.assertEqual("haul", owner_for_delete(shared_state, _ID))
                self.config.save("backend", "jdownloader")
                self.add_links.side_effect = [answer, answer]
                self.grab()
                self.assertEqual("jdownloader", owner_for_delete(shared_state, _ID))

    def test_receipt_stays_while_nothing_was_sent(self):
        self.prepare("haul")
        self.assertEqual("accepted", self.grab())
        self.assertTrue(self.remove("haul"))
        self.config.save("backend", "jdownloader")
        shared_state.update("device", False)

        def switch_back():
            self.config.save("backend", "haul")
            return self.reconnect()

        with patch.object(jd_connection, "connect_device", switch_back):
            self.assertEqual("unavailable", self.grab())
        self.add_links.assert_not_called()
        self.assertTrue(haul.owns(shared_state, _ID, include_removed=True))

    def test_mixed_mode_follows_the_selection_and_jobs_not_saved_servers(self):
        self.prepare()
        self.assertFalse(mixed_mode(shared_state))
        for name in _SERVERS:
            with self.subTest(name):
                self.config.save("backend", name)
                self.assertTrue(mixed_mode(shared_state))
        self.config.save("backend", "haul")
        self.assertEqual("accepted", self.grab())
        self.config.save("backend", "jdownloader")
        self.assertTrue(mixed_mode(shared_state))
        # An unreachable JDownloader must not stall the jobs still on Haul.
        shared_state.update("device", False)
        with patch.object(jd_connection, "connect_device", side_effect=AssertionError):
            self.assertFalse(contains(shared_state, _OTHER.package_id))
            failed = DataBase("failed")
            failed.store(_OTHER.package_id, json.dumps({"title": "Other.Release"}))
            with patch.object(shared_state, "get_db", DataBase, create=True):
                self.assertTrue(delete_package(shared_state, _OTHER.package_id))
            self.assertIsNone(failed.retrieve(_OTHER.package_id))
        self.assertTrue(self.remove("haul"))
        self.assertFalse(mixed_mode(shared_state))

    def test_failed_duplicate_check_reconnects_instead_of_raising(self):
        self.prepare()
        package = {"uuid": 1, "name": "Sample.Release", "comment": _OTHER.package_id}
        query = self.device.downloads.query_packages
        for failure in (False, None, RequestTimeoutException("fixture")):
            with self.subTest(failure=failure):
                query.side_effect = [failure, [package]]
                self.assertTrue(contains(shared_state, _OTHER.package_id))
                query.side_effect = [failure, failure]
                with patch.object(shared_state, "get_db", create=True) as get_db:
                    get_db.return_value.retrieve.return_value = None
                    self.assertFalse(package_id_exists(shared_state, _OTHER.package_id))


if __name__ == "__main__":
    unittest.main()
