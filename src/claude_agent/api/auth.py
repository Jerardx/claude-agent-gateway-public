"""Telegram WebApp ``initData`` validator.

Mini App opens an external URL on the user's device, then calls back into
our API. We can't trust ``chat_id``/``user_id`` from query strings —
anyone could craft them. Telegram solves this by signing every
``initData`` blob with HMAC-SHA256 keyed by ``HMAC(bot_token, "WebAppData")``.
We re-derive the key and compare hashes.

Reference: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app

The validator is small and standalone (no SDK), so it stays here as a
module-level function. ``aiohttp_middleware`` wraps it for the public
routes.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from aiohttp import web

from claude_agent.logging_setup import get_logger

log = get_logger("api.auth")


_MAX_INITDATA_AGE_SEC = 24 * 3600
# Header Mini App sends with each request (we agree on this in webapp/lib/api.ts).
_HEADER = "X-Telegram-Init-Data"


class AuthError(Exception):
    """Raised when initData is missing, malformed, or signature-invalid."""


def verify_init_data(init_data: str, bot_token: str) -> dict:
    """Return parsed dict if valid, raise :class:`AuthError` otherwise.

    Returned dict mirrors the keys in the initData query string, with
    ``user`` already JSON-decoded into a dict (so callers can read
    ``user.id``, ``user.username``, ...).
    """
    if not init_data:
        raise AuthError("missing initData")
    if not bot_token:
        raise AuthError("server not configured: bot_token missing")

    # parse_qsl preserves the order — matters because Telegram requires us to
    # sort fields when building the check-string.
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    hash_from_telegram = pairs.pop("hash", None)
    if not hash_from_telegram:
        raise AuthError("hash field missing")

    # Build the check_string: key=value pairs sorted by key, newline-joined.
    check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs.keys()))

    # secret_key = HMAC_SHA256("WebAppData", bot_token)
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    expected = hmac.new(
        secret_key, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected, hash_from_telegram):
        raise AuthError("hash mismatch")

    # Freshness — refuse stale initData (24h is the Telegram-suggested cap).
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        raise AuthError("auth_date is not numeric") from None
    if auth_date <= 0 or time.time() - auth_date > _MAX_INITDATA_AGE_SEC:
        raise AuthError("initData too old")

    # Decode the nested user JSON.
    user_raw = pairs.get("user", "")
    if user_raw:
        try:
            pairs["user"] = json.loads(user_raw)
        except json.JSONDecodeError as e:
            raise AuthError(f"user field is not valid JSON: {e}") from None

    return pairs


@web.middleware
async def telegram_auth_middleware(request: web.Request, handler):
    """Reject public requests without a valid initData header.

    ``/internal/*`` and ``/healthz`` are skipped — the former is reachable
    only over localhost and uses its own X-Dispatch-Token; the latter is a
    liveness probe and should not require auth.
    """
    path = request.path
    if path.startswith("/internal/") or path == "/healthz":
        return await handler(request)
    if not path.startswith("/api/"):
        return await handler(request)

    bot_token: str = request.app["webapp_bot_token"]
    init_data = request.headers.get(_HEADER, "")
    try:
        parsed = verify_init_data(init_data, bot_token)
    except AuthError as e:
        log.debug("api_auth_rejected", path=path, error=str(e))
        return web.json_response({"ok": False, "error": str(e)}, status=401)

    request["tg_user"] = parsed.get("user") or {}
    return await handler(request)
