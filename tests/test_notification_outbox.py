# -*- coding: utf-8 -*-

import json
import tempfile
import threading
import unittest
from unittest import mock

from bottle import Bottle

from quasarr.api import native
from quasarr.api.companion import setup_companion_routes
from quasarr.downloads import process_links, submit_final_download_urls
from quasarr.downloads.packages import delete_package
from quasarr.providers import shared_state
from quasarr.providers.notifications import discord, outbox, telegram
from quasarr.storage.config import Config
from quasarr.storage.sqlite_database import DataBase

PACKAGE_ID = "Quasarr_movies_" + "a" * 32
OTHER_ID = "Quasarr_movies_" + "b" * 32
TITLE = "Synthetic.Movie.2024.German.1080p-GRP"
WAIT_SECONDS = 10


class NotificationOutboxTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            mock.patch.object(
                shared_state,
                "values",
                {
                    "database": DataBase,
                    "config": Config,
                    "external_address": "https://quasarr.invalid",
                    "internal_address": "https://quasarr.invalid",
                    "helper_active": True,
                    "notification_settings": {
                        "discord_webhook": "https://discord.com/api/webhooks/1/t",
                        "telegram_bot_token": "synthetic",
                        "telegram_chat_id": "1",
                    },
                },
            )
        )
        self.enterContext(mock.patch.object(shared_state, "lock", threading.RLock()))
        shared_state.set_files(self.enterContext(tempfile.TemporaryDirectory()))
        # Patches end after the queue is idle, so nothing leaks into other tests.
        self.sent = []
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()
        self.ids = iter(range(1, 1000))
        for target, name, effect in (
            (discord, "send_tracked", self.discord_send),
            (discord, "edit", self.discord_edit),
            (discord, "send", self.discord_fallback),
            (telegram, "send", self.telegram_send),
        ):
            self.enterContext(mock.patch.object(target, name, side_effect=effect))
        for target, options in (
            ("notifications.resolve_poster_url", {"return_value": None}),
            ("auth.is_auth_enabled", {"return_value": False}),
        ):
            self.enterContext(mock.patch(f"quasarr.providers.{target}", **options))
        self.enterContext(
            mock.patch(
                "quasarr.downloads.filter_offline_links",
                side_effect=lambda links, **_: links,
            )
        )
        self.enterContext(
            mock.patch("quasarr.downloads.download_package", return_value=True)
        )
        outbox._references.clear()
        self.addCleanup(self.finish)

    def discord_send(self, _state, message, silent):
        self.started.set()
        self.gate.wait(WAIT_SECONDS)
        number = str(next(self.ids))
        self.sent.append(("create", number, message.title))
        return {"message_id": number, "webhook_fingerprint": "x", "silent": silent}

    def discord_edit(self, _state, reference, message):
        self.sent.append(("edit", reference["message_id"], message.description))
        return True

    def discord_fallback(self, _state, message, silent):
        self.sent.append(("create", None, message.description))
        return True

    def telegram_send(self, _state, message, silent):
        self.sent.append(("telegram", None, message.description))
        return True

    def finish(self):
        self.gate.set()
        self.assertTrue(outbox.drain_notifications(WAIT_SECONDS))

    def hang(self):
        self.started.clear()
        self.gate.clear()

    def grab(self, package_id=PACKAGE_ID, title=TITLE):
        return process_links(
            shared_state,
            {"links": [["https://filecrypt.cc/Container/A.html", "filecrypt"]]},
            title,
            "synthetic",
            package_id,
            None,
            "https://source.invalid/release",
            1,
            "XX",
        )

    def solve(self, package_id=PACKAGE_ID):
        return submit_final_download_urls(
            shared_state,
            ["https://hoster.invalid/file/1"],
            TITLE,
            "",
            package_id,
            remove_protected=True,
        )

    def row(self, package_id=PACKAGE_ID):
        raw = DataBase("protected").retrieve(package_id)
        return json.loads(raw) if raw else None

    def discord_calls(self):
        return [call[:2] for call in self.sent if call[0] != "telegram"]

    def callback(self, rule, **payload):
        app = Bottle()
        setup_companion_routes(app)
        route = next(r for r in app.routes if r.rule == f"/sponsors_helper/api/{rule}/")
        with mock.patch(
            "quasarr.api.companion.request",
            mock.Mock(json={"package_id": PACKAGE_ID, **payload}),
        ):
            return route.callback()

    def test_hanging_provider_does_not_delay_the_grab(self):
        self.hang()
        self.assertTrue(self.grab()["success"])
        # The provider is still blocked, yet the package is already visible.
        self.assertEqual([], self.sent)
        self.assertEqual(TITLE, self.row()["title"])
        self.assertNotIn("notifications", self.row())

        self.finish()
        self.assertEqual("1", self.row()["notifications"]["discord"]["message_id"])
        self.assertEqual("synthetic", self.row()["password"])

    def test_package_solved_before_its_first_message_edits_that_message(self):
        self.hang()
        self.grab()
        self.assertTrue(self.solve()["success"])
        self.assertIsNone(self.row())
        self.assertEqual([], self.sent)

        self.finish()
        self.assertEqual([("create", "1"), ("edit", "1")], self.discord_calls())
        self.assertEqual(
            [
                "Download will proceed, once the CAPTCHA has been solved.",
                "CAPTCHA solved automatically!",
            ],
            [text for kind, _, text in self.sent if kind == "telegram"],
        )
        self.assertIsNone(self.row())
        self.assertEqual({}, outbox._references)

    def test_update_racing_the_first_message_stays_behind_it(self):
        real_store = DataBase.update_store
        solvers = []

        def store_and_solve(db, key, value):
            real_store(db, key, value)
            if db._table == "protected":
                solvers.append(threading.Thread(target=self.solve))
                solvers[0].start()
                solvers[0].join(0.3)

        with mock.patch.object(DataBase, "update_store", store_and_solve):
            self.grab()
        solvers[0].join(WAIT_SECONDS)
        self.finish()
        self.assertEqual([("create", "1"), ("edit", "1")], self.discord_calls())

    def test_package_deleted_before_its_first_message_stays_deleted(self):
        self.hang()
        self.grab()
        with (
            mock.patch(
                "quasarr.downloads.backends.owner_for_delete", return_value=None
            ),
            mock.patch("quasarr.downloads.packages.StatsHelper", create=True),
        ):
            self.assertTrue(delete_package(shared_state, PACKAGE_ID))
        self.finish()
        self.assertEqual([("create", "1")], self.discord_calls())
        self.assertIsNone(self.row())

        # The same release gets the same ID when it is grabbed again.
        self.grab()
        self.solve()
        self.finish()
        self.assertEqual(("edit", "2"), self.discord_calls()[-1])

    def test_reference_survives_a_restart_in_the_row(self):
        self.grab()
        self.finish()
        outbox._references.clear()
        self.solve()
        self.finish()
        self.assertEqual(("edit", "1"), self.discord_calls()[-1])

    def test_disabled_package_keeps_the_reference_written_later(self):
        self.hang()
        self.grab()
        self.started.wait(WAIT_SECONDS)
        self.callback("disable", reason="synthetic")
        self.assertTrue(self.row()["disabled"])
        self.finish()

        row = self.row()
        self.assertTrue(row["disabled"])
        self.assertEqual("synthetic", row["password"])
        self.assertEqual("disabled", row["notifications"]["discord"]["case"])
        self.assertEqual([("create", "1"), ("edit", "1")], self.discord_calls())

    def test_disabling_never_revives_a_package_deleted_meanwhile(self):
        self.grab()
        self.finish()
        real_retrieve = DataBase.retrieve

        def retrieve_then_delete(db, key):
            value = real_retrieve(db, key)
            db.delete(key)
            return value

        with mock.patch.object(DataBase, "retrieve", retrieve_then_delete):
            result = self.callback("disable")
        self.assertEqual(404, result[1])
        self.assertIsNone(self.row())
        self.finish()
        self.assertEqual([("create", "1")], self.discord_calls())

    def test_rolled_back_native_grab_sends_no_message(self):
        self.hang()
        self.grab(OTHER_ID, "Other.Release")
        self.started.wait(WAIT_SECONDS)
        reference = {"title": TITLE, "url": "https://source.invalid/release"}

        def download(*_args, **_kwargs):
            return {**self.grab(), "package_id": PACKAGE_ID}

        with (
            mock.patch.object(native, "download", download),
            mock.patch.object(native, "connection_lost", return_value=True),
            mock.patch.object(native, "_expected_package_id", return_value=PACKAGE_ID),
            mock.patch.object(
                native.native_downloads, "downloads_snapshot", return_value=([], set())
            ),
            self.assertRaises(native.ApiError),
        ):
            native._run_grab("release", reference, "movies", "Radarr/6")

        self.assertIsNone(self.row())
        self.finish()
        self.assertEqual(
            ["Other.Release"], [text for kind, _, text in self.sent if kind == "create"]
        )

    def test_rollback_keeps_an_update_of_an_earlier_package(self):
        self.hang()
        self.grab()
        self.solve()
        outbox.discard_grab_notification(PACKAGE_ID)
        self.finish()
        self.assertEqual([("create", "1"), ("edit", "1")], self.discord_calls())

    def test_long_outage_drops_the_oldest_waiting_messages(self):
        self.hang()
        with mock.patch.object(outbox, "MAX_QUEUED", 3):
            self.grab(title="Release.0")
            self.assertTrue(self.started.wait(WAIT_SECONDS))
            for number in range(1, 7):
                self.grab("Quasarr_movies_" + str(number) * 32, f"Release.{number}")
            self.assertEqual(3, len(outbox._jobs))
        self.finish()
        self.assertEqual(
            ["Release.0", "Release.4", "Release.5", "Release.6"],
            [text for kind, _, text in self.sent if kind == "create"],
        )

    def test_failing_message_does_not_stop_later_ones(self):
        with mock.patch(
            "quasarr.providers.notifications.resolve_poster_url",
            side_effect=[RuntimeError("synthetic"), None],
        ):
            self.grab()
            self.grab(OTHER_ID, "Other.Release")
            self.finish()
        self.assertEqual([("create", "1")], self.discord_calls())

    def test_failing_discord_does_not_suppress_telegram(self):
        with mock.patch.object(discord, "send_tracked", side_effect=OSError):
            self.grab()
            self.finish()
        self.assertEqual(["telegram"], [kind for kind, *_ in self.sent])

    def test_shutdown_sends_what_it_can_and_never_waits_for_an_outage(self):
        self.grab()
        self.assertTrue(outbox.drain_notifications(WAIT_SECONDS))
        self.assertEqual([("create", "1")], self.discord_calls())

        self.hang()
        self.grab(OTHER_ID)
        self.assertFalse(outbox.drain_notifications(0.05))


if __name__ == "__main__":
    unittest.main()
