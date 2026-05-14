"""AllowlistMiddleware must also gate CallbackQuery — not just Message.

The inline picker keyboards posted by ``send_agent_picker`` are visible
to every member of the group. Without callback-side filtering, any
non-allowlisted member could press a button and trigger /stop / /compact
/ /new on any registered agent. These tests lock that behaviour in.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiogram.types import CallbackQuery

from claude_agent.bot.middlewares import AllowlistMiddleware


def _cb(*, user_id: int | None, chat_id: int, chat_type: str = "supergroup"):
    """Build a CallbackQuery-shaped duck.

    We use ``MagicMock(spec=CallbackQuery)`` so ``isinstance(cb,
    CallbackQuery)`` evaluates True (Python honours ``__class__`` via
    spec) without dragging in Pydantic's full model validation — which
    would require dozens of required fields we don't care about here.
    """
    cb = MagicMock(spec=CallbackQuery)
    cb.from_user = SimpleNamespace(id=user_id) if user_id is not None else None
    cb.message = SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type=chat_type)
    )
    cb.data = "ag:stop:alpha"
    return cb


async def _capture(event: Any, data: dict[str, Any]):
    """Record that the middleware actually forwarded the event."""
    return {"reached_handler": True}


@pytest.fixture
def mw():
    return AllowlistMiddleware(
        allowed_user_ids=[111],
        allowed_group_ids=[-1000],
        bot_username="cartman_cto_bot",
        bot_id=42,
        group_require_mention=False,
        open_group_ids=None,
    )


async def test_callback_passes_when_user_and_group_allowlisted(mw):
    cb = _cb(user_id=111, chat_id=-1000)
    result = await mw(_capture, cb, {})
    assert result == {"reached_handler": True}


async def test_callback_dropped_when_user_not_allowlisted(mw):
    """Someone else in the (allowlisted) group pressing the button must
    NOT trigger the action."""
    cb = _cb(user_id=222, chat_id=-1000)
    result = await mw(_capture, cb, {})
    assert result is None


async def test_callback_dropped_when_group_not_allowlisted(mw):
    """Even if the user is allowlisted, the group itself must be."""
    cb = _cb(user_id=111, chat_id=-9999)
    result = await mw(_capture, cb, {})
    assert result is None


async def test_callback_in_private_chat_requires_user(mw):
    cb_ok = _cb(user_id=111, chat_id=111, chat_type="private")
    assert (await mw(_capture, cb_ok, {})) == {"reached_handler": True}

    cb_bad = _cb(user_id=222, chat_id=222, chat_type="private")
    assert (await mw(_capture, cb_bad, {})) is None


async def test_callback_missing_user_dropped(mw):
    cb = _cb(user_id=None, chat_id=-1000)
    assert (await mw(_capture, cb, {})) is None


async def test_open_group_skips_user_check(mw):
    """Open-group rule from the Message branch carries over: anyone in
    the public chat can press buttons."""
    mw_open = AllowlistMiddleware(
        allowed_user_ids=[111],
        allowed_group_ids=[-1000],
        bot_username="bot",
        bot_id=42,
        group_require_mention=False,
        open_group_ids=[-1000],
    )
    cb = _cb(user_id=999, chat_id=-1000)
    assert (await mw_open(_capture, cb, {})) == {"reached_handler": True}
