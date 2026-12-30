# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import re
import time
from hashlib import sha256
from urllib.parse import urlsplit

import requests

from quasarr.constants import SESSION_REQUEST_TIMEOUT_SECONDS
from quasarr.i18n import translate
from quasarr.providers.log import info
from quasarr.providers.notifications.helpers.notification_message import (
    NotificationFactsEntry,
    NotificationLinkEntry,
    NotificationMessage,
    NotificationTextEntry,
    NotificationValueEntry,
)
from quasarr.providers.version import get_client_user_agent

_API = "https://slack.com/api"
_CHANNEL = re.compile(r"[CGD][A-Z0-9]+")
_TIMESTAMP = re.compile(r"\d+\.\d+")
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")
_MAX_RETRY_SECONDS = 60
SETTINGS_RETRY_SECONDS = 5


class SlackError(Exception):
    """A safe Slack error code suitable for display."""


class SlackRateLimited(SlackError):
    """Do not send a replacement message after a rate-limited edit."""


def valid_channel(channel):
    return bool(_CHANNEL.fullmatch(channel))


def _credentials(shared_state):
    settings = shared_state.values.get("notification_settings")
    if not isinstance(settings, dict):
        return "", ""
    token = str(settings.get("slack_bot_token") or "").strip()
    channel = str(settings.get("slack_channel_id") or "").strip()
    return (token, channel) if token and valid_channel(channel) else ("", "")


def _escape(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _render(message):
    if not isinstance(message, NotificationMessage):
        return None
    lines = [_escape(message.title), _escape(message.description)]
    for entry in message.entries:
        if isinstance(entry, NotificationTextEntry):
            value = _escape(entry.text)
        elif isinstance(entry, NotificationValueEntry):
            value = _escape(entry.value)
        elif isinstance(entry, NotificationFactsEntry):
            value = " | ".join(
                f"{_escape(fact.label)}: {_escape(fact.value)}" for fact in entry.facts
            )
        elif isinstance(entry, NotificationLinkEntry):
            value = _escape(entry.text)
            try:
                url = urlsplit(entry.url)
            except ValueError:
                url = None
            if url and url.scheme in ("http", "https") and url.netloc:
                safe_url = _escape(entry.url).replace("|", "%7C")
                target = (
                    entry.link_text
                    if entry.link_text and entry.link_text in entry.text
                    else entry.text
                )
                if target:
                    before, _, after = entry.text.partition(target)
                    value = f"{_escape(before)}<{safe_url}|{_escape(target)}>{_escape(after)}"
        else:
            continue
        lines.append(f"{_escape(entry.title)}: {value}")
    return "\n".join(line for line in lines if line)


def _request(
    token, method, payload, *, raise_errors=False, retry_seconds=_MAX_RETRY_SECONDS
):
    try:
        for attempt in range(2):
            response = requests.post(
                f"{_API}/{method}",
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": get_client_user_agent(),
                },
                timeout=SESSION_REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            if response.status_code != 429:
                break
            if attempt:
                info(translate("Slack rate limit reached."))
                raise SlackRateLimited("rate_limited")
            try:
                delay = int(response.headers.get("Retry-After", "1"))
            except (TypeError, ValueError):
                delay = 1
            time.sleep(max(1, min(delay, retry_seconds)))
        if response.status_code != 200:
            info(
                translate(
                    "Slack request failed with HTTP status {status}.",
                    status=response.status_code,
                )
            )
            if raise_errors:
                raise SlackError(f"http_{response.status_code}")
            return None
        result = response.json()
        if not isinstance(result, dict) or result.get("ok") is not True:
            code = result.get("error") if isinstance(result, dict) else None
            code = (
                code
                if isinstance(code, str) and _ERROR_CODE.fullmatch(code)
                else "unknown_error"
            )
            info(translate("Slack rejected the notification: {error}.", error=code))
            if raise_errors:
                raise SlackError(code)
            return None
        return result
    except (requests.RequestException, ValueError):
        info(translate("Slack notification request failed."))
        if raise_errors:
            raise SlackError("request_failed") from None
        return None


def _fingerprint(token, channel):
    return sha256(f"{token}\0{channel}".encode()).hexdigest()


def send_tracked(
    shared_state,
    message,
    silent=False,
    *,
    raise_errors=False,
    retry_seconds=_MAX_RETRY_SECONDS,
):
    """Send a message and return the reference needed for later edits."""
    token, channel = _credentials(shared_state)
    text = _render(message)
    if not token or not text:
        return None
    result = _request(
        token,
        "chat.postMessage",
        {
            "channel": channel,
            "text": text,
            "unfurl_links": False,
            "unfurl_media": False,
        },
        raise_errors=raise_errors,
        retry_seconds=retry_seconds,
    )
    if not result:
        return None
    timestamp = result.get("ts")
    if (
        not isinstance(result.get("channel"), str)
        or not valid_channel(result["channel"])
        or not isinstance(timestamp, str)
        or not _TIMESTAMP.fullmatch(timestamp)
    ):
        return None
    return {
        "channel": result["channel"],
        "ts": timestamp,
        "fingerprint": _fingerprint(token, channel),
    }


def send(
    shared_state,
    message,
    silent=False,
    *,
    raise_errors=False,
    retry_seconds=_MAX_RETRY_SECONDS,
):
    """Send a Slack message. Slack controls notification delivery per user."""
    return bool(
        send_tracked(
            shared_state,
            message,
            silent=silent,
            raise_errors=raise_errors,
            retry_seconds=retry_seconds,
        )
    )


def edit(shared_state, reference, message):
    token, channel = _credentials(shared_state)
    if not token or not isinstance(reference, dict):
        return False
    timestamp = reference.get("ts")
    if (
        not isinstance(reference.get("channel"), str)
        or not valid_channel(reference["channel"])
        or reference.get("fingerprint") != _fingerprint(token, channel)
        or not isinstance(timestamp, str)
        or not _TIMESTAMP.fullmatch(timestamp)
    ):
        return False
    text = _render(message)
    if not text:
        return False
    return bool(
        _request(
            token,
            "chat.update",
            {"channel": reference["channel"], "ts": timestamp, "text": text},
        )
    )
