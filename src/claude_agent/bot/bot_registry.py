"""In-memory registry of our own bots running in this gateway process.

When multiple agents (bots) coexist in the same Telegram group, the
AllowlistMiddleware needs to know which `@*_bot` mentions or replies-to-bot
correspond to OUR siblings (so the unmentioned bot stays silent and lets the
mentioned one answer). It must NOT silence the bot on every random `@some_bot`
appearing in a quoted log line or an unrelated text.

This module is intentionally tiny: a thread-safe set of usernames + bot ids.
Each agent registers itself at startup and unregisters on shutdown.
"""
from __future__ import annotations

import threading

_lock = threading.Lock()
_usernames: set[str] = set()  # lowercase, no leading '@'
_bot_ids: set[int] = set()


def register(username: str | None, bot_id: int | None) -> None:
    with _lock:
        if username:
            _usernames.add(username.lower())
        if bot_id is not None:
            _bot_ids.add(int(bot_id))


def unregister(username: str | None, bot_id: int | None) -> None:
    with _lock:
        if username:
            _usernames.discard(username.lower())
        if bot_id is not None:
            _bot_ids.discard(int(bot_id))


def has_username(username: str | None) -> bool:
    """Is the given @username one of our own bots?"""
    if not username:
        return False
    with _lock:
        return username.lower().lstrip("@") in _usernames


def has_bot_id(bot_id: int | None) -> bool:
    """Is the given numeric bot id one of our own bots?"""
    if bot_id is None:
        return False
    with _lock:
        return int(bot_id) in _bot_ids


def snapshot() -> tuple[set[str], set[int]]:
    """Debug helper — returns a copy of current registry contents."""
    with _lock:
        return set(_usernames), set(_bot_ids)
