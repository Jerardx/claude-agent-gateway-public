"""Regression test for the /status bug — dispatched turns must register
with ``ActiveTasks`` so the operator sees the agent as busy (and ``/stop``
can interrupt it).

Earlier, ``_run_dispatched_turn`` awaited ``run_turn`` inline, so
``handle.active_tasks`` never saw the in-flight work. The TaskService
correctly transitioned the row to ``in_progress`` and ``/tasks`` showed
it, but ``/status`` (which only reads ``ActiveTasks``) lied. The fix
wraps ``run_turn`` in an ``asyncio.Task`` and registers it.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from claude_agent.runner import dispatch_handler
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.agent_registry import AgentHandle, AgentRegistry
from claude_agent.runner.chat_queue import PerChatQueue


# ── tiny fakes ──────────────────────────────────────────────────────────────
#
# We don't want to spin up aiogram, Claude SDK, or SQLite for a unit-level
# regression — what we're verifying is purely "did the dispatched turn put
# itself on ActiveTasks while in flight".


class _FakeSessionStore:
    async def get(self, *_args, **_kwargs) -> None:
        return None

    async def save(self, *_args, **_kwargs) -> None:
        return None


class _FakeHot:
    async def append(self, *_args, **_kwargs) -> None:
        return None


class _FakeBot:
    async def send_message(self, *_args, **_kwargs) -> None:
        return None


@dataclass
class _FakeAgentCfg:
    workspace: str = "."
    model: str = "claude-sonnet-4-5"
    env: dict[str, str] | None = None
    system_reminder_group: str | None = None
    system_reminder_private: str | None = None
    mcp_servers: list[Any] | None = None
    permission_mode: str | None = None
    allowed_tools: list[str] | None = None
    disallowed_tools: list[str] | None = None

    def resolve_token(self) -> str | None:
        return None


def _make_handle(name: str, active_tasks: ActiveTasks) -> AgentHandle:
    settings = SimpleNamespace(
        gateway=SimpleNamespace(
            webhook_enabled=False, webhook_port=0, webhook_token=None
        )
    )
    return AgentHandle(
        name=name,
        bot=_FakeBot(),
        cfg=_FakeAgentCfg(),
        settings=settings,  # type: ignore[arg-type]
        chat_queue=PerChatQueue(),
        hot=_FakeHot(),  # type: ignore[arg-type]
        session_store=_FakeSessionStore(),  # type: ignore[arg-type]
        active_tasks=active_tasks,
        bot_id=42,
        bot_username="kyle_research_bot",
    )


@pytest.fixture
async def registered_agent(monkeypatch):
    """Register a stub kyle_research handle for the duration of one test."""
    active = ActiveTasks()
    handle = _make_handle("kyle_research", active)
    await AgentRegistry.register(handle)

    # Neutralise external side effects: no Telegram, no MCP wiring, no
    # task service. Just the dispatch plumbing under test.
    async def _noop_send(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(dispatch_handler, "send_response_to_chat", _noop_send)
    monkeypatch.setattr(
        dispatch_handler, "build_mcp_servers", lambda *_a, **_kw: {}
    )
    monkeypatch.setattr(dispatch_handler, "_task_service", None)
    # Reset the loop guard between tests so multiple consecutive calls in
    # the same window don't trip it.
    dispatch_handler._loop_history.clear()

    try:
        yield handle, active
    finally:
        await AgentRegistry.unregister("kyle_research")
        await handle.chat_queue.close()


async def test_dispatched_turn_marks_agent_active(registered_agent, monkeypatch):
    """While run_turn is awaiting, ActiveTasks must report the agent as
    busy for (agent, chat_id). The moment run_turn returns, the registry
    is cleaned up by ActiveTasks' done-callback."""
    handle, active = registered_agent
    chat_id = 12345
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_run_turn(*_args, **_kwargs):
        started.set()
        await release.wait()
        return ("ok", None)

    monkeypatch.setattr(dispatch_handler, "run_turn", slow_run_turn)

    # Sanity: idle before dispatch.
    assert await active.is_active("kyle_research", chat_id) is False

    result = await dispatch_handler.dispatch_turn(
        target_agent="kyle_research",
        message="ping",
        chat_id=chat_id,
        thread_id=None,
        from_agent="cartman_cto",
    )
    assert result["ok"] is True

    # Wait until the chat-queue worker picks up the closure and starts the
    # fake run_turn. Once started.is_set, the asyncio.Task must already be
    # registered with ActiveTasks (registration happens BEFORE awaiting).
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert await active.is_active("kyle_research", chat_id) is True

    # Let run_turn finish; ActiveTasks should auto-clean via done-callback.
    release.set()
    for _ in range(100):
        if not await active.is_active("kyle_research", chat_id):
            break
        await asyncio.sleep(0.01)
    assert await active.is_active("kyle_research", chat_id) is False


async def test_stop_cancels_dispatched_turn(registered_agent, monkeypatch):
    """/stop calls ``ActiveTasks.cancel`` — for dispatched turns this must
    now interrupt the in-flight run_turn instead of being a no-op."""
    handle, active = registered_agent
    chat_id = 12345
    started = asyncio.Event()
    cancelled_inside = asyncio.Event()

    async def hanging_run_turn(*_args, **_kwargs):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled_inside.set()
            raise
        return ("ok", None)  # unreachable

    monkeypatch.setattr(dispatch_handler, "run_turn", hanging_run_turn)

    result = await dispatch_handler.dispatch_turn(
        target_agent="kyle_research",
        message="long task",
        chat_id=chat_id,
        thread_id=None,
        from_agent="cartman_cto",
    )
    assert result["ok"] is True

    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert await active.is_active("kyle_research", chat_id) is True

    cancelled = await active.cancel("kyle_research", chat_id)
    assert cancelled is True

    await asyncio.wait_for(cancelled_inside.wait(), timeout=2.0)

    for _ in range(100):
        if not await active.is_active("kyle_research", chat_id):
            break
        await asyncio.sleep(0.01)
    assert await active.is_active("kyle_research", chat_id) is False
