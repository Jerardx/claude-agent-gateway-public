"""Unit tests for the agent-picker module.

The picker has three moving pieces — keyboard layout, callback_data
parsing, and the action dispatch table. We cover each in isolation so a
future change to one (e.g. renaming a callback prefix) breaks one
focused test instead of a giant integration assertion.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from claude_agent.bot.handlers import agent_picker
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.agent_registry import AgentHandle, AgentRegistry


# ── stubs ───────────────────────────────────────────────────────────────────


class _StubSessions:
    """Replays a fixed session map; .clear() empties the matching slot."""

    def __init__(self, sids: dict[tuple[str, int], str | None] | None = None) -> None:
        self._sids = dict(sids or {})

    async def get(self, name: str, chat_id: int) -> str | None:
        return self._sids.get((name, chat_id))

    async def clear(self, name: str, chat_id: int) -> None:
        self._sids[(name, chat_id)] = None


class _StubHot:
    def __init__(self, workspace: Path, count: int = 0, size_bytes: int = 0) -> None:
        self.workspace = workspace
        self._count = count
        self._size_bytes = size_bytes

    async def stats(self) -> dict[str, int]:
        return {"count": self._count, "size_bytes": self._size_bytes}


def _make_handle(
    name: str,
    *,
    tmp_path: Path,
    active_tasks: ActiveTasks,
    hot_count: int = 0,
    hot_bytes: int = 0,
    sids: dict[tuple[str, int], str | None] | None = None,
) -> AgentHandle:
    ws = tmp_path / name
    ws.mkdir(parents=True, exist_ok=True)
    return AgentHandle(
        name=name,
        bot=SimpleNamespace(),  # type: ignore[arg-type]
        cfg=SimpleNamespace(model="claude-sonnet-4-6"),  # type: ignore[arg-type]
        settings=SimpleNamespace(),  # type: ignore[arg-type]
        chat_queue=SimpleNamespace(),  # type: ignore[arg-type]
        hot=_StubHot(ws, hot_count, hot_bytes),  # type: ignore[arg-type]
        session_store=_StubSessions(sids),  # type: ignore[arg-type]
        active_tasks=active_tasks,
        bot_id=hash(name) & 0xFFFF,
        bot_username=f"{name}_bot",
    )


@pytest.fixture
async def three_agents(tmp_path):
    """alpha (active), bravo (idle, has session), charlie (idle, no session)."""
    active = ActiveTasks()
    chat_id = -42
    snap = dict(AgentRegistry._agents)
    AgentRegistry._agents.clear()
    try:
        a = _make_handle(
            "alpha",
            tmp_path=tmp_path,
            active_tasks=active,
            hot_count=5,
            hot_bytes=4096,
            sids={("alpha", chat_id): "a1b2c3d4-deadbeef"},
        )
        b = _make_handle(
            "bravo",
            tmp_path=tmp_path,
            active_tasks=active,
            hot_count=2,
            hot_bytes=1024,
            sids={("bravo", chat_id): "fedcba98-cafebabe"},
        )
        c = _make_handle(
            "charlie",
            tmp_path=tmp_path,
            active_tasks=active,
            hot_count=0,
            hot_bytes=0,
        )
        for h in (a, b, c):
            await AgentRegistry.register(h)

        # alpha has a live task in this chat.
        live = asyncio.create_task(asyncio.sleep(60))
        await active.register("alpha", chat_id, live)

        try:
            yield {"chat_id": chat_id, "handles": {"alpha": a, "bravo": b, "charlie": c}, "live_task": live}
        finally:
            live.cancel()
            try:
                await live
            except asyncio.CancelledError:
                pass
            for n in ("alpha", "bravo", "charlie"):
                await AgentRegistry.unregister(n)
    finally:
        AgentRegistry._agents.update(snap)


# ── keyboard builders ───────────────────────────────────────────────────────


async def test_stop_keyboard_orders_active_first(three_agents):
    chat_id = three_agents["chat_id"]
    rows = await agent_picker._collect_all(chat_id)
    kb = agent_picker.build_stop_keyboard(rows, responding_agent="bravo")

    # Each row is a list with one button + final cancel row.
    body = kb.inline_keyboard
    assert body[-1][0].callback_data == "ag:cancel"
    agent_buttons = [row[0] for row in body[:-1]]

    # alpha is active → first button.
    assert agent_buttons[0].text.startswith("● alpha")
    assert agent_buttons[0].callback_data == "ag:stop:alpha"

    # bravo is the responder → marked with ⟳, not ●.
    bravo_btn = next(b for b in agent_buttons if "bravo" in b.text)
    assert bravo_btn.text.startswith("⟳ bravo")
    assert "отвечает" in bravo_btn.text

    # charlie is just idle.
    charlie_btn = next(b for b in agent_buttons if "charlie" in b.text)
    assert charlie_btn.text.startswith("○ charlie")
    assert "idle" in charlie_btn.text


async def test_compact_keyboard_sorts_by_hot_size(three_agents):
    chat_id = three_agents["chat_id"]
    rows = await agent_picker._collect_all(chat_id)
    kb = agent_picker.build_compact_keyboard(rows)

    agent_buttons = [row[0] for row in kb.inline_keyboard[:-1]]
    # alpha has 4K HOT, bravo 1K, charlie 0 — heaviest first.
    assert "alpha" in agent_buttons[0].text
    assert "HOT 4K" in agent_buttons[0].text
    # callback_data must reach 64-byte Telegram limit comfortably.
    for b in agent_buttons:
        assert len(b.callback_data.encode("utf-8")) <= 64


async def test_new_keyboard_lists_sessions(three_agents):
    chat_id = three_agents["chat_id"]
    rows = await agent_picker._collect_all(chat_id)
    kb = agent_picker.build_new_keyboard(rows)

    agent_buttons = [row[0] for row in kb.inline_keyboard[:-1]]
    # alpha and bravo have sessions → sort first (alphabetical among them);
    # charlie has none → after.
    assert "alpha" in agent_buttons[0].text
    assert "a1b2c3d4" in agent_buttons[0].text
    charlie_btn = next(b for b in agent_buttons if "charlie" in b.text)
    assert "—" in charlie_btn.text


# ── callback parsing ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ag:stop:kenny_devops", ("stop", "kenny_devops")),
        ("ag:compact:butters_pa", ("compact", "butters_pa")),
        ("ag:new:randy_smm", ("new", "randy_smm")),
        ("ag:cancel", ("cancel", None)),
        ("garbage", ("", None)),
        ("", ("", None)),
        # Names containing colons are NOT supported (we split with maxsplit=1)
        # — keep the parser asserting the two-part form.
        ("ag:stop", ("stop", None)),
    ],
)
def test_parse_callback_data(raw, expected):
    assert agent_picker._parse_data(raw) == expected


# ── action dispatch ─────────────────────────────────────────────────────────


async def test_do_stop_cancels_active_task(three_agents):
    chat_id = three_agents["chat_id"]
    handle = three_agents["handles"]["alpha"]
    # alpha has a live task.
    assert await handle.active_tasks.is_active("alpha", chat_id) is True

    result = await agent_picker._do_stop(handle, chat_id)
    assert "<b>alpha</b>" in result
    assert "остановлен" in result

    # The task is now cancelled — give the loop a moment to settle.
    for _ in range(50):
        if not await handle.active_tasks.is_active("alpha", chat_id):
            break
        await asyncio.sleep(0.01)
    assert await handle.active_tasks.is_active("alpha", chat_id) is False


async def test_do_stop_reports_idle(three_agents):
    """For an agent with no in-flight task we surface that fact instead
    of pretending we cancelled something."""
    chat_id = three_agents["chat_id"]
    handle = three_agents["handles"]["bravo"]
    result = await agent_picker._do_stop(handle, chat_id)
    assert "нет активного хода" in result


async def test_do_new_clears_session(three_agents):
    chat_id = three_agents["chat_id"]
    handle = three_agents["handles"]["bravo"]

    # Pre-state: bravo has a session.
    assert await handle.session_store.get("bravo", chat_id) is not None
    result = await agent_picker._do_new(handle, chat_id)
    assert "сессия очищена" in result
    assert await handle.session_store.get("bravo", chat_id) is None


# ── send_agent_picker happy path ────────────────────────────────────────────


class _StubMessage:
    """Captures replies so the test can inspect them."""

    def __init__(self, chat_id: int, chat_type: str = "supergroup") -> None:
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.replies: list[tuple[str, dict[str, Any]]] = []

    async def reply(self, text: str, **kwargs: Any) -> None:
        self.replies.append((text, kwargs))


async def test_send_agent_picker_emits_keyboard(three_agents):
    chat_id = three_agents["chat_id"]
    msg = _StubMessage(chat_id)
    await agent_picker.send_agent_picker(
        msg, "stop", responding_agent="bravo"  # type: ignore[arg-type]
    )
    assert len(msg.replies) == 1
    text, kwargs = msg.replies[0]
    assert "Какому агенту остановить" in text
    kb = kwargs["reply_markup"]
    # One button per agent + cancel row.
    assert len(kb.inline_keyboard) == 4


async def test_send_agent_picker_unknown_command_is_safe(three_agents):
    """Defensive — handlers should never pass an unknown command, but
    if they do we log + return rather than raise."""
    msg = _StubMessage(three_agents["chat_id"])
    # Should not raise, should not reply with a keyboard.
    await agent_picker.send_agent_picker(
        msg, "delete-everything", responding_agent="bravo"  # type: ignore[arg-type]
    )
    assert msg.replies == []


async def test_send_agent_picker_no_agents(tmp_path):
    """When the registry is empty the picker degrades to a plain reply
    — otherwise we'd emit a keyboard with only a cancel button."""
    snap = dict(AgentRegistry._agents)
    AgentRegistry._agents.clear()
    try:
        msg = _StubMessage(-99)
        await agent_picker.send_agent_picker(
            msg, "stop", responding_agent="anyone"  # type: ignore[arg-type]
        )
        assert len(msg.replies) == 1
        text, kwargs = msg.replies[0]
        assert "Нет зарегистрированных" in text
        assert "reply_markup" not in kwargs
    finally:
        AgentRegistry._agents.update(snap)
