"""Smoke test for /status rendering.

The previous format laid out 6+ lines per agent — a "wall of zeroes" once
the South Park team grew to six bots. The redesign is a single monospace
``<pre>`` table. This test fixes the layout to a known shape so future
changes that quietly break the column math will fail visibly.

It doesn't run aiogram or real memory stores: a stub ``Message`` plus
in-memory fakes for ``AgentHandle`` are enough to exercise the renderer.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from claude_agent.bot.handlers.commands import handle_status
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.agent_registry import AgentHandle, AgentRegistry


# ── stubs ───────────────────────────────────────────────────────────────────


class _StubSessions:
    def __init__(self, sid: str | None) -> None:
        self._sid = sid

    async def get(self, _agent: str, _chat: int) -> str | None:
        return self._sid


class _StubHot:
    """Mimics HotMemory enough for handle_status: .stats() and .workspace.

    workspace points at a temp dir so the WarmMemory/ColdMemory size lookups
    don't blow up trying to read non-existent paths."""

    def __init__(self, workspace: Path, count: int, size_bytes: int) -> None:
        self.workspace = workspace
        self._count = count
        self._size_bytes = size_bytes

    async def stats(self) -> dict[str, int]:
        return {"count": self._count, "size_bytes": self._size_bytes}


class _StubMessage:
    """Bare-minimum stand-in for aiogram.types.Message used by handle_status."""

    def __init__(self, chat_id: int) -> None:
        self.chat = SimpleNamespace(id=chat_id)
        self.sent: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.sent.append((text, kwargs))


def _make_handle(
    name: str,
    *,
    tmp_path: Path,
    active_tasks: ActiveTasks,
    sid: str | None = None,
    hot_count: int = 0,
    hot_bytes: int = 0,
    model: str = "claude-sonnet-4-6",
) -> AgentHandle:
    ws = tmp_path / name
    ws.mkdir(parents=True, exist_ok=True)
    # cfg must expose .model — handler reads handle.cfg.model directly.
    return AgentHandle(
        name=name,
        bot=SimpleNamespace(),  # type: ignore[arg-type]
        cfg=SimpleNamespace(model=model),  # type: ignore[arg-type]
        settings=SimpleNamespace(),  # type: ignore[arg-type]
        chat_queue=SimpleNamespace(),  # type: ignore[arg-type]
        hot=_StubHot(ws, hot_count, hot_bytes),  # type: ignore[arg-type]
        session_store=_StubSessions(sid),  # type: ignore[arg-type]
        active_tasks=active_tasks,
        bot_id=hash(name) & 0xFFFF,
        bot_username=f"{name}_bot",
    )


# Mix opus + sonnet so the model column is exercised, not just placeholder
# values. cartman_cto runs on the heaviest model (CTO needs to think) — this
# also keeps the column-width math non-trivial (different lengths).
_MODEL_BY_AGENT = {
    "butters_pa": "claude-sonnet-4-6",
    "cartman_cto": "claude-opus-4-5",
    "kenny_devops": "claude-sonnet-4-6",
    "kyle_research": "claude-sonnet-4-6",
    "randy_smm": "claude-haiku-4-5",
    "stan_copy": "claude-sonnet-4-6",
}


@pytest.fixture
async def six_agents(tmp_path):
    """Register a realistic six-agent South Park lineup."""
    active = ActiveTasks()
    names = list(_MODEL_BY_AGENT.keys())
    handles = []
    for i, n in enumerate(names):
        h = _make_handle(
            n,
            tmp_path=tmp_path,
            active_tasks=active,
            sid=f"{i:08x}-deadbeef-cafe" if i % 2 == 0 else None,
            hot_count=i,
            hot_bytes=i * 1024,
            model=_MODEL_BY_AGENT[n],
        )
        await AgentRegistry.register(h)
        handles.append(h)
    try:
        yield handles
    finally:
        for n in names:
            await AgentRegistry.unregister(n)


async def test_status_renders_one_line_per_agent(six_agents):
    """The new format is ``<icon> <b>name</b> — model — state`` on a
    single line per agent. No <pre> block, no memory/session columns —
    those were unreadable on mobile."""
    msg = _StubMessage(chat_id=-1001234567890)
    await handle_status(
        message=msg,  # type: ignore[arg-type]
        agent_name="cartman_cto",
        session_store=None,  # unused — handler reads each agent's own store
        hot=None,  # unused — handler reads each agent's own HOT
        active_tasks=None,  # unused
    )

    assert len(msg.sent) == 1
    text, kwargs = msg.sent[0]
    assert kwargs.get("parse_mode") == "HTML"

    # Header: agent count + chat id, no <pre>.
    assert "🤖 Агенты" in text
    assert "<b>6</b>" in text
    assert "-1001234567890" in text
    assert "<pre>" not in text
    # Sanity: previous-format markers must be gone.
    assert "Сессия" not in text
    assert "HOT" not in text
    assert "WARM" not in text
    assert "COLD" not in text
    assert "Модель" not in text  # the column header is gone; "sonnet" stays

    lines = text.split("\n")
    # 1 header + 1 blank + 6 agent rows + 1 blank + 1 legend = 10
    assert len(lines) == 10, lines

    # AgentRegistry sorts names alphabetically; the body keeps that order.
    expected_order = [
        "butters_pa",
        "cartman_cto",
        "kenny_devops",
        "kyle_research",
        "randy_smm",
        "stan_copy",
    ]
    body = lines[2:8]
    for i, name in enumerate(expected_order):
        assert f"<b>{name}</b>" in body[i], (
            f"row {i} should contain {name}: {body[i]!r}"
        )

    # No agent should be flagged "отвечает" any more — that pseudo-state
    # was indistinguishable from "received the /status command" and so
    # mislabelled the orchestrator (cartman_cto) as permanently busy in
    # groups with group_require_mention=False. State is now derived from
    # real in-flight work in ActiveTasks only.
    assert "отвечает" not in text
    assert "⟳" not in text

    # No tasks registered in the fixture → everyone is idle.
    idle_rows = [r for r in body if r.startswith("○ ")]
    assert len(idle_rows) == 6

    # Model labels: cartman_cto runs opus 4.5; randy is haiku 4.5; rest sonnet 4.6.
    cartman_row = next(r for r in body if "cartman_cto" in r)
    assert "opus 4.5" in cartman_row
    butters_row = next(r for r in body if "butters_pa" in r)
    assert "sonnet 4.6" in butters_row
    randy_row = next(r for r in body if "randy_smm" in r)
    assert "haiku 4.5" in randy_row

    # Legend on its own line at the bottom — two glyphs only.
    assert lines[-1] == "<i>● активен · ○ idle</i>"


async def test_status_does_not_mark_receiver_as_responding(tmp_path):
    """Regression: even when the receiving bot (``agent_name``) has NO
    live task, it must render as ``○ idle`` — not ``⟳ отвечает``.

    This was the bug: in a group with multiple of our bots the
    orchestrator (``group_require_mention=False``) is the only one that
    sees a bare ``/status``, and the previous logic outranked its
    ActiveTasks state with the static "отвечает" label. Result: cartman
    looked permanently busy in the listing.
    """
    snap = dict(AgentRegistry._agents)
    AgentRegistry._agents.clear()
    try:
        active = ActiveTasks()
        h = _make_handle("cartman_cto", tmp_path=tmp_path, active_tasks=active)
        await AgentRegistry.register(h)
        try:
            msg = _StubMessage(chat_id=-1003716085765)
            await handle_status(
                message=msg,  # type: ignore[arg-type]
                agent_name="cartman_cto",  # cartman receives the /status
                session_store=None,
                hot=None,
                active_tasks=None,
            )
        finally:
            await AgentRegistry.unregister("cartman_cto")
    finally:
        AgentRegistry._agents.update(snap)

    text = msg.sent[0][0]
    cartman_line = next(line for line in text.split("\n") if "cartman_cto" in line)
    assert cartman_line.startswith("○ "), cartman_line
    assert "idle" in cartman_line
    assert "отвечает" not in cartman_line
    assert "⟳" not in cartman_line


async def test_status_marks_active_agent_separately(tmp_path):
    """An agent with a live task in ActiveTasks renders as ●/активен.
    The bot that received /status (``alpha`` here) has no real in-flight
    work so it must render as ○/idle — receiving the command does NOT
    promote a row to active any more."""
    snap = dict(AgentRegistry._agents)
    AgentRegistry._agents.clear()
    try:
        active = ActiveTasks()
        h_a = _make_handle("alpha", tmp_path=tmp_path, active_tasks=active)
        h_b = _make_handle("bravo", tmp_path=tmp_path, active_tasks=active)
        await AgentRegistry.register(h_a)
        await AgentRegistry.register(h_b)

        # Register a real in-flight task for bravo in this chat.
        chat_id = -42
        import asyncio
        live = asyncio.create_task(asyncio.sleep(60))
        try:
            await active.register("bravo", chat_id, live)

            msg = _StubMessage(chat_id=chat_id)
            await handle_status(
                message=msg,  # type: ignore[arg-type]
                agent_name="alpha",  # alpha receives the command; no real task
                session_store=None,
                hot=None,
                active_tasks=None,
            )
        finally:
            live.cancel()
            try:
                await live
            except asyncio.CancelledError:
                pass
            await AgentRegistry.unregister("alpha")
            await AgentRegistry.unregister("bravo")
    finally:
        AgentRegistry._agents.update(snap)

    text = msg.sent[0][0]
    lines = text.split("\n")
    alpha_line = next(line for line in lines if "alpha" in line)
    bravo_line = next(line for line in lines if "bravo" in line)
    assert alpha_line.startswith("○ ") and "idle" in alpha_line
    assert "отвечает" not in alpha_line
    assert bravo_line.startswith("● ") and "активен" in bravo_line


@pytest.mark.parametrize(
    "model,expected_cell",
    [
        ("claude-sonnet-4-6", "sonnet 4.6"),
        ("claude-opus-4-7", "opus 4.7"),
        ("claude-haiku-4-5", "haiku 4.5"),
        ("", "—"),
        # Custom/unknown model — fall back to a truncated raw string. The
        # /status formatter caps unknown ids at 22 chars; "some-custom-deployment"
        # is exactly 22 so it survives intact.
        ("some-custom-deployment", "some-custom-deployment"),
        # Older Anthropic naming (version digits BEFORE family) — we don't
        # try to invent a version, just surface the family.
        ("claude-3-5-sonnet-20241022", "sonnet"),
    ],
)
async def test_model_label_renders_short_form(
    tmp_path, model, expected_cell
):
    """The private _short_model helper must produce the expected label
    for each model the operator can plausibly configure."""
    snap = dict(AgentRegistry._agents)
    AgentRegistry._agents.clear()
    try:
        active = ActiveTasks()
        h = _make_handle(
            "probe",
            tmp_path=tmp_path,
            active_tasks=active,
            model=model,
        )
        await AgentRegistry.register(h)
        msg = _StubMessage(chat_id=1)
        try:
            await handle_status(
                message=msg,  # type: ignore[arg-type]
                agent_name="probe",
                session_store=None,
                hot=None,
                active_tasks=None,
            )
        finally:
            await AgentRegistry.unregister("probe")
    finally:
        AgentRegistry._agents.update(snap)

    text = msg.sent[0][0]
    probe_line = next(line for line in text.split("\n") if "probe" in line)
    assert expected_cell in probe_line, (
        f"model={model!r}: expected {expected_cell!r} in line {probe_line!r}"
    )


async def test_status_empty_registry(tmp_path, monkeypatch):
    """With no registered agents we keep the old one-liner — no empty table."""
    # Make sure we start from a clean registry. The fixture above unregisters
    # in teardown but this test runs in isolation.
    msg = _StubMessage(chat_id=42)
    # AgentRegistry is process-global; any leftover agents would break this
    # test. Snapshot and restore.
    snapshot = dict(AgentRegistry._agents)
    AgentRegistry._agents.clear()
    try:
        await handle_status(
            message=msg,  # type: ignore[arg-type]
            agent_name="ghost",
            session_store=None,
            hot=None,
            active_tasks=None,
        )
    finally:
        AgentRegistry._agents.update(snapshot)
    assert msg.sent == [("Нет зарегистрированных агентов.", {})]
