import unittest
from unittest.mock import MagicMock, patch

from quasarr.providers import cloudflare, xem_metadata
from quasarr.providers.notifications import discord, pushover, telegram
from quasarr.providers.notifications.helpers.notification_message import (
    NotificationMessage,
)
from quasarr.providers.version import get_client_user_agent, get_version


class ClientUserAgentTests(unittest.TestCase):
    def test_client_user_agent_uses_project_version(self):
        self.assertEqual(f"Quasarr/{get_version()}", get_client_user_agent())

    def test_browser_solver_requests_use_client_user_agent(self):
        shared_state = MagicMock()
        response = MagicMock()
        response.json.return_value = {
            "status": "ok",
            "solution": {
                "url": "https://source.invalid",
                "status": 200,
                "headers": [],
                "cookies": [],
                "response": "",
            },
        }

        with (
            patch.object(cloudflare, "is_browser_solver_available", return_value=True),
            patch.object(
                cloudflare,
                "embedded_solver_url",
                return_value="unix+json://%2Ftmp%2Fbrowser.sock/command",
            ),
            patch.object(cloudflare, "solver_request", return_value=response) as post,
        ):
            cloudflare.browser_solver_get(shared_state, "https://source.invalid")

        self.assertEqual(
            get_client_user_agent(),
            post.call_args.kwargs["headers"]["User-Agent"],
        )

    def test_discord_requests_use_client_user_agent(self):
        with (
            patch.object(
                discord,
                "_get_discord_webhook",
                return_value="https://discord.invalid/api/webhooks/1/token",
            ),
            patch.object(discord, "_render_payload", return_value={}),
            patch.object(discord.requests, "post") as post,
        ):
            post.return_value = MagicMock(status_code=204)
            self.assertTrue(discord.send(MagicMock(), MagicMock()))

        self.assertEqual(
            get_client_user_agent(),
            post.call_args.kwargs["headers"]["User-Agent"],
        )

    def test_telegram_requests_use_client_user_agent(self):
        response = MagicMock()
        response.json.return_value = {"ok": True, "result": {}}
        with patch.object(telegram.requests, "get", return_value=response) as get:
            telegram._telegram_get("https://telegram.invalid", "getMe", {})

        self.assertEqual(
            get_client_user_agent(),
            get.call_args.kwargs["headers"]["User-Agent"],
        )

    def test_pushover_requests_use_client_user_agent(self):
        shared_state = MagicMock()
        shared_state.values = {
            "notification_settings": {
                "pushover_api_token": "synthetic-token",
                "pushover_user_key": "synthetic-user",
            }
        }
        response = MagicMock(status_code=200)
        response.json.return_value = {"status": 1}
        message = NotificationMessage(title="Synthetic", description="Description")
        with patch.object(pushover.requests, "post", return_value=response) as post:
            self.assertTrue(pushover.send(shared_state, message))

        self.assertEqual(
            get_client_user_agent(),
            post.call_args.kwargs["headers"]["User-Agent"],
        )

    def test_xem_requests_use_client_user_agent(self):
        response = MagicMock()
        response.json.return_value = {"result": "success", "data": {}}
        with (
            patch.object(xem_metadata, "_get_db"),
            patch.object(xem_metadata.requests, "get", return_value=response) as get,
        ):
            self.assertEqual({}, xem_metadata._fetch_all_names())

        self.assertEqual(
            get_client_user_agent(),
            get.call_args.kwargs["headers"]["User-Agent"],
        )


if __name__ == "__main__":
    unittest.main()
