# -*- coding: utf-8 -*-

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from quasarr.providers.notifications import (
    send_notification,
    send_tracked_notification,
    slack,
    update_release_notification,
)
from quasarr.providers.notifications.helpers.notification_message import (
    NotificationFact,
    NotificationFactsEntry,
    NotificationLinkEntry,
    NotificationMessage,
    NotificationTextEntry,
    NotificationValueEntry,
)
from quasarr.storage.setup.notifications import (
    _validate_notification_provider_credentials,
)


class SlackTests(unittest.TestCase):
    def setUp(self):
        self.state = SimpleNamespace(
            values={
                "notification_settings": {
                    "slack_bot_token": "xoxb-synthetic-token",
                    "slack_channel_id": "C1234567890",
                    "toggles": {"slack": {"captcha": True}},
                }
            }
        )
        self.message = NotificationMessage(
            "Example <title>",
            "Description & details",
            (
                NotificationTextEntry("Text", "hello"),
                NotificationValueEntry("Value", "42"),
                NotificationFactsEntry("Facts", (NotificationFact("Size", "1 GB"),)),
                NotificationLinkEntry(
                    "Link", "Open", "https://example.invalid/", "Open"
                ),
            ),
        )

    def response(self, data, status=200):
        response = Mock(status_code=status, headers={"Retry-After": "2"})
        response.json.return_value = data
        return response

    @patch("quasarr.providers.notifications.slack.requests.post")
    def test_tracked_send_and_edit(self, post):
        post.return_value = self.response(
            {"ok": True, "channel": "C1234567890", "ts": "123.456"}
        )
        reference = slack.send_tracked(self.state, self.message)
        self.assertEqual(reference["ts"], "123.456")
        self.assertNotIn("xoxb-synthetic-token", str(reference))
        args, kwargs = post.call_args
        self.assertTrue(args[0].endswith("/chat.postMessage"))
        self.assertEqual(
            kwargs["headers"]["Authorization"], "Bearer xoxb-synthetic-token"
        )
        self.assertIn("&lt;title&gt;", kwargs["json"]["text"])
        self.assertIn("<https://example.invalid/|Open>", kwargs["json"]["text"])
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(slack.edit(self.state, reference, self.message))
        self.assertTrue(post.call_args.args[0].endswith("/chat.update"))
        self.assertEqual(post.call_args.kwargs["json"]["ts"], "123.456")
        self.state.values["notification_settings"]["slack_bot_token"] = "xoxb-changed"
        self.assertFalse(slack.edit(self.state, reference, self.message))
        self.assertEqual(post.call_count, 2)

    @patch("quasarr.providers.notifications.slack.requests.post")
    def test_failures_do_not_escape(self, post):
        for response in (
            self.response({"ok": False, "error": "missing_scope"}),
            self.response({}, 500),
            self.response({"ok": True, "channel": "C1234567890"}),
        ):
            with self.subTest(response=response):
                post.return_value = response
                self.assertFalse(slack.send(self.state, self.message))
        post.side_effect = requests.Timeout()
        self.assertFalse(slack.send(self.state, self.message))
        post.side_effect = None
        post.return_value.json.side_effect = ValueError()
        self.assertFalse(slack.send(self.state, self.message))

    @patch("quasarr.providers.notifications.slack.time.sleep")
    @patch("quasarr.providers.notifications.slack.requests.post")
    def test_rate_limit_retries_and_respects_cap(self, post, sleep):
        limited = self.response({}, 429)
        limited.headers["Retry-After"] = "30"
        post.side_effect = [
            limited,
            self.response({"ok": True, "channel": "C1234567890", "ts": "123.456"}),
        ]
        self.assertTrue(slack.send(self.state, self.message))
        sleep.assert_called_once_with(30)
        self.assertEqual(post.call_count, 2)

    @patch("quasarr.providers.notifications.slack.time.sleep")
    @patch("quasarr.providers.notifications.slack.requests.post")
    def test_settings_test_keeps_short_retry(self, post, sleep):
        limited = self.response({}, 429)
        limited.headers["Retry-After"] = "30"
        post.side_effect = [
            limited,
            self.response({"ok": True, "channel": "C1234567890", "ts": "123.456"}),
        ]
        self.assertTrue(
            slack.send(
                self.state, self.message, retry_seconds=slack.SETTINGS_RETRY_SECONDS
            )
        )
        sleep.assert_called_once_with(5)

    @patch("quasarr.providers.notifications.slack.time.sleep")
    @patch("quasarr.providers.notifications.slack.requests.post")
    @patch("quasarr.providers.notifications._build_message")
    def test_rate_limited_edit_does_not_post_replacement(self, build, post, sleep):
        build.return_value = self.message
        post.return_value = self.response({}, 429)
        reference = {
            "channel": "C1234567890",
            "ts": "123.456",
            "fingerprint": slack._fingerprint("xoxb-synthetic-token", "C1234567890"),
        }
        release = {"title": "Example", "notifications": {"slack": reference}}
        self.assertFalse(update_release_notification(self.state, release, "disabled"))
        self.assertEqual(post.call_count, 2)
        self.assertTrue(
            all(call.args[0].endswith("/chat.update") for call in post.call_args_list)
        )
        sleep.assert_called_once_with(2)

    def test_links_use_the_selected_text(self):
        message = NotificationMessage(
            "Example",
            "",
            (
                NotificationLinkEntry(
                    "Source",
                    "Open this link now",
                    "https://example.invalid/?a=1&b=2",
                    "this link",
                ),
                NotificationLinkEntry(
                    "Details", "View details", "https://example.invalid/x"
                ),
            ),
        )
        text = slack._render(message)
        self.assertIn("Open <https://example.invalid/?a=1&amp;b=2|this link> now", text)
        self.assertIn("<https://example.invalid/x|View details>", text)

    @patch("quasarr.providers.notifications.slack.requests.post")
    def test_safe_error_code_and_returned_channel(self, post):
        post.return_value = self.response({"ok": False, "error": "missing_scope"})
        with self.assertRaisesRegex(slack.SlackError, "^missing_scope$"):
            slack.send(self.state, self.message, raise_errors=True)
        post.return_value = self.response({"ok": False, "error": "secret text!"})
        with self.assertRaisesRegex(slack.SlackError, "^unknown_error$"):
            slack.send(self.state, self.message, raise_errors=True)
        post.return_value = self.response(
            {"ok": True, "channel": "C9999999999", "ts": "123.456"}
        )
        reference = slack.send_tracked(self.state, self.message)
        self.assertEqual(reference["channel"], "C9999999999")
        self.assertTrue(slack.edit(self.state, reference, self.message))
        self.assertEqual(post.call_args.kwargs["json"]["channel"], "C9999999999")

    def test_credentials_validation(self):
        validate = _validate_notification_provider_credentials
        self.assertIsNone(
            validate("", "", "", "", "", "xoxb-synthetic-token", "C1234567890")
        )
        self.assertIsNotNone(
            validate(
                "", "", "", "", "", "xoxb-synthetic-token", "https://example.invalid"
            )
        )
        self.assertIsNotNone(validate("", "", "", "", "", "", "C1234567890"))
        self.assertIsNotNone(validate("", "", "", "", "", "invalid", "C1234567890"))

    @patch("quasarr.providers.notifications.slack.send_tracked")
    @patch("quasarr.providers.notifications._build_message")
    def test_dispatch_toggle_and_reference(self, build, send):
        build.return_value = self.message
        send.return_value = {"channel": "C1234567890", "ts": "123.456"}
        refs = send_tracked_notification(self.state, "Example", "captcha")
        self.assertEqual(refs["slack"]["case"], "captcha")
        self.assertFalse(build.call_args.kwargs["include_poster"])
        self.state.values["notification_settings"]["toggles"]["slack"]["captcha"] = (
            False
        )
        self.assertEqual(
            send_tracked_notification(self.state, "Example", "captcha"), {}
        )
        self.assertEqual(send.call_count, 1)
        self.assertFalse(send_notification(self.state, "Example", "captcha"))

    @patch("quasarr.providers.notifications.slack.edit", return_value=True)
    @patch("quasarr.providers.notifications._build_message")
    def test_update_edits_existing_message(self, build, edit):
        build.return_value = self.message
        reference = {"channel": "C1234567890", "ts": "123.456"}
        release = {"title": "Example", "notifications": {"slack": reference}}
        self.assertTrue(update_release_notification(self.state, release, "solved"))
        self.assertEqual(reference["case"], "solved")
        edit.assert_called_once_with(self.state, reference, self.message)

    @patch("quasarr.providers.notifications.slack.send_tracked")
    @patch("quasarr.providers.notifications.slack.send")
    @patch("quasarr.providers.notifications.slack.edit", return_value=False)
    @patch("quasarr.providers.notifications._build_message")
    def test_failed_edit_falls_back(self, build, edit, send, tracked):
        build.return_value = self.message
        send.return_value = True
        tracked.return_value = {"channel": "C1234567890", "ts": "456.789"}
        for case in ("solved", "disabled"):
            with self.subTest(case=case):
                release = {
                    "title": "Example",
                    "notifications": {"slack": {"ts": "123.456"}},
                }
                self.assertTrue(update_release_notification(self.state, release, case))
                if case == "disabled":
                    self.assertEqual(
                        release["notifications"]["slack"]["case"], "disabled"
                    )
                    self.assertEqual(release["notifications"]["slack"]["ts"], "456.789")
        send.assert_called_once_with(self.state, self.message)
        tracked.assert_called_once_with(self.state, self.message)

    def test_settings_page_exposes_slack(self):
        from quasarr.web.settings import _notifications

        html = _notifications(
            {"notification_settings": self.state.values["notification_settings"]}
        )
        for marker in (
            'data-provider="slack"',
            'id="notification-slack-token"',
            'id="notification-slack-channel-id"',
            'data-test-provider="slack"',
            'id="notif-slack-captcha"',
        ):
            self.assertIn(marker, html)
        self.assertIn('id="silent-slack" hidden', html)
