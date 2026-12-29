"""The 2Captcha account behind automatic CAPTCHA solving: key check and cached balance."""

import hashlib
import threading
import time
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

import requests

from quasarr.providers import shared_state
from quasarr.providers.version import get_client_user_agent

LOW_BALANCE = 1
CHECK_INTERVAL = 60
INVALID_KEY_ERRORS = {"ERROR_KEY_DOES_NOT_EXIST", "ERROR_WRONG_USER_KEY"}

_checking = threading.Lock()


def request_account(key):
    """Ask 2Captcha: (state, balance); the state is unknown when it gives no clear answer."""
    try:
        reply = requests.get(
            "https://2captcha.com/res.php",
            params={"key": key, "action": "getbalance", "json": "1"},
            headers={"User-Agent": get_client_user_agent()},
            timeout=10,
        )
        reply.raise_for_status()
        payload = reply.json()
    except (requests.RequestException, ValueError):
        return "unknown", None
    if not isinstance(payload, dict):
        return "unknown", None
    if payload.get("status") != 1:
        invalid = payload.get("request") in INVALID_KEY_ERRORS
        return ("invalid" if invalid else "unknown"), None
    try:
        balance = Decimal(str(payload.get("request")))
    except InvalidOperation:
        return "unknown", None
    if not balance.is_finite():
        return "unknown", None
    if balance <= 0:
        state = "empty"
    elif balance < LOW_BALANCE:
        state = "low"
    else:
        state = "ok"
    # Round down, so a balance below a limit never reads as the limit itself.
    amount = balance.quantize(Decimal("0.01"), ROUND_FLOOR)
    return state, f"{'-' if amount < 0 else ''}${abs(amount)}"


def _digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _cached(key):
    account = shared_state.values.get("twocaptcha_account") or {}
    return account if account.get("key") == _digest(key) else {}


def cached_account(key):
    """Last known (state, balance) of a key, without any network access."""
    if not key:
        return "missing", None
    account = _cached(key)
    return account.get("state", "unknown"), account.get("balance")


def remember_account(key, state, balance):
    shared_state.update(
        "twocaptcha_account",
        {
            "key": _digest(key),
            "state": state,
            "balance": balance,
            "checked_at": time.time(),
        },
    )


def refresh_account(key):
    """Update the cached account when it is due; only one request runs at a time."""
    if not key or time.time() - _cached(key).get("checked_at", 0) < CHECK_INTERVAL:
        return
    if not _checking.acquire(blocking=False):
        return
    try:
        account = request_account(key)
        # An unclear answer keeps what was last known about the key.
        remember_account(
            key, *(cached_account(key) if account[0] == "unknown" else account)
        )
    finally:
        _checking.release()
