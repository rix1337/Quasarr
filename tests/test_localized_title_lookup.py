import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from json import dumps, loads
from types import SimpleNamespace
from unittest.mock import patch

import requests

from quasarr.providers import imdb_metadata, solver_transport
from quasarr.providers.hostname_issues import BrowserBusyError

ID = "tt0000001"


def page(titles=(("US", "Synthetic Title"),), **title):
    edges = [
        {
            "node": {
                "country": {"id": country},
                "displayableProperty": {"value": {"plainText": text}},
            }
        }
        for country, text in titles
    ]
    data = {"title": {"akas": {"edges": edges}, **title}}
    payload = {"props": {"pageProps": {"contentData": {"data": data}}}}
    return (
        '<html><script id="__NEXT_DATA__" type="application/json">'
        f"{dumps(payload)}</script></html>"
    )


NO_TITLE = page()
WITH_TITLE = page([("DE", "Synthetischer Titel")])


def answer(text, status=200):
    return SimpleNamespace(status_code=status, text=text)


def solved(text, status=200, state="ok"):
    return SimpleNamespace(
        status_code=status,
        json=lambda: {"status": state, "solution": {"response": text}},
    )


class FakeDB:
    def __init__(self):
        self.values = {}

    def retrieve(self, key):
        return self.values.get(key)

    def update_store(self, key, value):
        self.values[key] = value


class LocalizedTitleLookupTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.solver_url = None
        for target, kwargs in (
            ("_get_db", {"return_value": self.db}),
            ("_lookup_arr_record", {"return_value": None}),
            ("embedded_solver_url", {"side_effect": lambda: self.solver_url}),
            ("warn", {}),
        ):
            patcher = patch.object(imdb_metadata, target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(imdb_metadata.requests, "get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(imdb_metadata, "solver_request")
        self.solver = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(
            lambda: self.assertEqual({}, imdb_metadata._title_lookups, "left behind")
        )

    def look_up(self, imdb_id=ID, language="de", deadline=None):
        return imdb_metadata.get_localized_title(
            None, imdb_id, language, deadline=deadline
        )

    def stored(self):
        return [key for key in self.db.values if ":no-title:" in key]

    def held(self, *results):
        """Requests that block until released, then answer with `results` in turn."""
        started, release = threading.Event(), threading.Event()
        results = iter(results)

        def get(*_args, **_kwargs):
            started.set()
            release.wait(5)
            result = next(results)
            if isinstance(result, BaseException):
                raise result
            return result

        self.get.side_effect = get
        return started, release

    def together(self, count, started, release, **waiter):
        """Results of a first caller and of `count - 1` that join while it runs."""
        joined = threading.Semaphore(0)
        original = threading.Event.wait

        def wait(event, timeout=None):
            if event is not started and event is not release:
                joined.release()
            return original(event, timeout)

        with ThreadPoolExecutor(count) as pool:
            leader = pool.submit(self.look_up)
            self.assertTrue(started.wait(5))
            lookup = imdb_metadata._title_lookups[(ID, "de")]
            with patch.object(lookup.done, "wait", lambda t: wait(lookup.done, t)):
                waiters = [
                    pool.submit(self.look_up, **waiter) for _ in range(count - 1)
                ]
                for _ in waiters:
                    self.assertTrue(joined.acquire(timeout=5))
                release.set()
                return [leader, *waiters]

    # one lookup for everyone

    def test_concurrent_callers_share_one_request(self):
        started, release = self.held(answer(WITH_TITLE))
        futures = self.together(9, started, release)
        self.assertEqual({"Synthetischer Titel"}, {f.result(5) for f in futures})
        self.assertEqual(1, self.get.call_count)

    def test_concurrent_callers_share_one_missing_title(self):
        started, release = self.held(answer(NO_TITLE))
        futures = self.together(9, started, release)
        self.assertEqual({None}, {f.result(5) for f in futures})
        self.assertEqual(1, self.get.call_count)

    def test_other_titles_and_languages_do_not_wait(self):
        started, release = self.held(answer(WITH_TITLE))
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.look_up)
            self.assertTrue(started.wait(5))
            self.get.side_effect = None
            self.get.return_value = answer(NO_TITLE)
            try:
                self.assertIsNone(self.look_up("tt0000002"))
                self.assertIsNone(self.look_up(language="fr"))
                self.assertFalse(first.done())
            finally:
                release.set()
            self.assertEqual("Synthetischer Titel", first.result(5))
        self.assertEqual(3, self.get.call_count)
        self.get.return_value = answer(NO_TITLE)
        self.look_up("tt0000003", "de")
        self.look_up("tt0000003", "fr")
        self.assertEqual(5, self.get.call_count)

    # the stored "no title"

    def test_a_missing_title_is_asked_for_once_until_it_expires(self):
        self.get.return_value = answer(NO_TITLE)
        self.assertIsNone(self.look_up())
        self.assertIsNone(self.look_up())
        self.assertEqual(1, self.get.call_count)

        self.get.return_value = answer(WITH_TITLE)
        now = time.time()
        with patch.object(imdb_metadata.time, "time") as clock:
            clock.return_value = now + imdb_metadata.NO_TITLE_TTL_SECONDS - 60
            self.assertIsNone(self.look_up())
            clock.return_value = now + imdb_metadata.NO_TITLE_TTL_SECONDS + 60
            self.assertEqual("Synthetischer Titel", self.look_up())
        self.assertEqual(2, self.get.call_count)

    def test_a_clock_set_back_does_not_extend_the_expiry(self):
        key = imdb_metadata._no_title_key(ID, "de")
        self.db.values[key] = str(time.time() + 10**6)
        self.get.return_value = answer(WITH_TITLE)
        self.assertEqual("Synthetischer Titel", self.look_up())

    def test_an_unreadable_entry_is_ignored(self):
        self.db.values[imdb_metadata._no_title_key(ID, "de")] = "broken"
        self.get.return_value = answer(WITH_TITLE)
        self.assertEqual("Synthetischer Titel", self.look_up())

    def test_the_metadata_row_keeps_its_format(self):
        row = dumps(
            {
                "title": "Synthetic Title",
                "year": 2030,
                "poster_link": "https://images.invalid/p.jpg",
                "localized": {"en": "Synthetic Title"},
                "ttl": time.time() + 600,
            }
        )
        self.db.values[ID] = row
        self.get.return_value = answer(NO_TITLE)
        self.assertIsNone(self.look_up())
        self.assertEqual(row, self.db.values[ID])
        self.assertEqual(1, len(self.stored()))

    def test_a_title_known_by_now_beats_the_stored_miss(self):
        self.get.return_value = answer(NO_TITLE)
        self.look_up()
        imdb_metadata._update_cache(ID, "localized", "Synthetischer Titel", "de")
        self.assertEqual("Synthetischer Titel", self.look_up())
        self.assertIn("de", loads(self.db.values[ID])["localized"])

    def test_the_browser_page_must_agree(self):
        self.solver_url = "unix+json://browser/command"
        self.get.return_value = answer(NO_TITLE)
        self.solver.return_value = solved(NO_TITLE)
        self.look_up()
        self.look_up()
        self.assertEqual((1, 1), (self.get.call_count, self.solver.call_count))
        self.assertEqual(1, len(self.stored()))

    def test_an_empty_aka_list_is_an_answer(self):
        self.get.return_value = answer(page([]))
        self.look_up()
        self.assertEqual(1, len(self.stored()))

    def test_failed_pages_are_never_stored(self):
        unreadable = page([("US", "")])
        cases = {
            "timeout": requests.Timeout(),
            "dropped": requests.ConnectionError(),
            "429": answer(NO_TITLE, 429),
            "503": answer(NO_TITLE, 503),
            "challenge": answer("<html><script>challenge()</script></html>"),
            "challenge status": answer("<html></html>", 202),
            "empty": answer(""),
            "broken json": answer('<script id="__NEXT_DATA__">{"props":</script>'),
            "other page": answer('<script id="__NEXT_DATA__">{"props":{}}</script>'),
            "changed list": answer(unreadable),
            "missing rows": answer(page([], akas={"edges": [], "total": 4})),
            "no list": answer(page([], akas=None)),
            "other title": answer(page(id="tt9999999")),
        }
        for browser in (False, True):
            self.solver_url = "unix+json://browser/command" if browser else None
            self.solver.return_value = solved(NO_TITLE)
            for name, result in cases.items():
                with self.subTest(name, browser=browser):
                    self.get.side_effect = [result]
                    self.assertIsNone(self.look_up())
                    self.assertEqual([], self.stored())

    def test_failed_browser_pages_are_never_stored(self):
        self.solver_url = "unix+json://browser/command"
        cases = {
            "busy": BrowserBusyError(),
            "timeout": requests.Timeout(),
            "status": solved(NO_TITLE, status=500),
            "failed": solved(NO_TITLE, state="error"),
            "challenge": solved("<html>challenge</html>"),
            "nothing": solved(None),
        }
        self.get.return_value = answer(NO_TITLE)
        for name, result in cases.items():
            with self.subTest(name):
                self.solver.side_effect = [result]
                self.assertIsNone(self.look_up())
                self.assertEqual([], self.stored())

    def test_a_parser_error_is_never_stored(self):
        self.get.return_value = answer(NO_TITLE)
        with patch.object(
            imdb_metadata.IMDbHTML, "_parse_localized_title", side_effect=ValueError
        ):
            self.assertIsNone(self.look_up())
        self.assertEqual([], self.stored())

    def test_a_spent_deadline_is_never_stored(self):
        self.solver_url = "unix+json://browser/command"

        def slow(*_args, **_kwargs):
            time.sleep(0.1)
            return answer(NO_TITLE)

        self.get.side_effect = slow
        self.assertIsNone(self.look_up(deadline=time.time() + 0.05))
        self.solver.assert_not_called()
        self.assertEqual([], self.stored())

    # those who wait

    def test_a_waiter_leaves_at_its_own_deadline(self):
        started, release = self.held(answer(WITH_TITLE))
        with ThreadPoolExecutor(1) as pool:
            leader = pool.submit(self.look_up)
            self.assertTrue(started.wait(5))
            try:
                with solver_transport.track_browser_busy():
                    deadline = time.time() + 0.1
                    self.assertIsNone(self.look_up(deadline=deadline))
                    # a feed tells "out of time" from "no title" by the clock
                    self.assertGreaterEqual(time.time(), deadline)
                    # the search result must not be cached as empty
                    self.assertIsNotNone(solver_transport.browser_was_busy())
                with solver_transport.track_browser_busy(until=time.time() + 0.1):
                    self.assertIsNone(self.look_up())
                self.assertFalse(leader.done())
            finally:
                release.set()
            self.assertEqual("Synthetischer Titel", leader.result(5))
        self.assertEqual(1, self.get.call_count)

    def test_waiters_retry_together_after_a_dropped_connection(self):
        started, release = self.held(requests.ConnectionError(), answer(WITH_TITLE))
        leader, *waiters = self.together(5, started, release)
        self.assertIsNone(leader.result(5))
        self.assertEqual({"Synthetischer Titel"}, {f.result(5) for f in waiters})
        self.assertEqual(2, self.get.call_count)

    def test_waiters_survive_a_crashed_lookup(self):
        started, release = self.held(answer(WITH_TITLE), answer(WITH_TITLE))
        with patch.object(
            imdb_metadata, "_update_cache", side_effect=[RuntimeError("crash"), None]
        ):
            leader, waiter = self.together(2, started, release)
            self.assertIsInstance(leader.exception(5), RuntimeError)
            self.assertEqual("Synthetischer Titel", waiter.result(5))

    def test_waiters_do_not_repeat_a_slow_failure(self):
        started, release = self.held(requests.Timeout())
        with patch.object(imdb_metadata, "_TITLE_RETRY_SECONDS", 0):
            futures = self.together(5, started, release)
            self.assertEqual({None}, {f.result(5) for f in futures})
        self.assertEqual(1, self.get.call_count)

    def test_a_waiter_takes_over_when_the_first_runs_out_of_time(self):
        self.solver_url = "unix+json://browser/command"
        self.solver.return_value = solved(WITH_TITLE)
        started, release = self.held(answer(NO_TITLE), answer(NO_TITLE))
        with (
            patch.object(imdb_metadata, "_TITLE_RETRY_SECONDS", 0),
            ThreadPoolExecutor(2) as pool,
        ):
            deadline = time.time() + 0.1
            leader = pool.submit(self.look_up, deadline=deadline)
            self.assertTrue(started.wait(5))
            waiter = pool.submit(self.look_up)
            time.sleep(0.15)
            release.set()
            self.assertIsNone(leader.result(5))
            self.assertEqual("Synthetischer Titel", waiter.result(5))
        self.assertEqual(1, self.solver.call_count)

    def test_waiters_learn_that_the_browser_was_busy(self):
        self.solver_url = "unix+json://browser/command"
        self.solver.side_effect = lambda *_a, **_k: solver_transport._refuse()
        started, release = self.held(answer(NO_TITLE))
        look_up = self.look_up
        busy = []

        def tracked(**kwargs):
            with solver_transport.track_browser_busy():
                title = look_up(**kwargs)
                busy.append(solver_transport.browser_was_busy() is not None)
                return title

        with (
            patch.object(self, "look_up", tracked),
            patch.object(imdb_metadata, "_TITLE_RETRY_SECONDS", 0),
        ):
            futures = self.together(4, started, release)
            self.assertEqual({None}, {f.result(5) for f in futures})
        self.assertEqual([True] * 4, busy)
        self.assertEqual([], self.stored())


if __name__ == "__main__":
    unittest.main()
