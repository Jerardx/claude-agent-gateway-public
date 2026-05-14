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


async def test_status_renders_one_row_per_agent(six_agents):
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

    # Header: chat + agent count line.
    assert "-1001234567890" in text
    assert "агентов: <b>6</b>" in text

    # Monospace block is present and well-formed.
    assert "<pre>" in text and "</pre>" in text
    pre = text.split("<pre>", 1)[1].split("</pre>", 1)[0]
    rows = pre.split("\n")
    # 1 header + 1 separator + 6 agent rows
    assert len(rows) == 8, rows

    # Each agent appears exactly once (registry sorted alphabetically).
    expected_order = [
        "butters_pa",
        "cartman_cto",
        "kenny_devops",
        "kyle_research",
        "randy_smm",
        "stan_copy",
    ]
    body = rows[2:]
    for i, name in enumerate(expected_order):
        assert name in body[i], f"row {i} should contain {name}: {body[i]!r}"

    # The responding agent (cartman_cto) is the only one marked with the arrow.
    arrow_rows = [r for r in body if "→" in r]
    assert len(arrow_rows) == 1
    assert "cartman_cto" in arrow_rows[0]

    # Legend is present, in Russian.
    assert "отвечает" in text
    assert "активен" in text
    assert "idle" in text

    # Model column: header label + short forms for the configured models.
    assert "Модель" in rows[0]
    # cartman_cto runs opus 4.5; sonnet/haiku for the rest.
    assert "opus 4.5" in arrow_rows[0]
    butters_row = next(r for r in body if "butters_pa" in r)
    assert "sonnet 4.6" in butters_row
    randy_row = next(r for r in body if "randy_smm" in r)
    assert "haiku 4.5" in randy_row


@pytest.mark.parametrize(
    "model,expected_cell",
    [
        ("claude-sonnet-4-6", "sonnet 4.6"),
        ("claude-opus-4-5", "opus 4.5"),
        ("claude-haiku-4-5", "haiku 4.5"),
        ("", "—"),
        # Custom/unknown model — fall back to a truncated raw string.
        ("some-custom-deployment", "some-custom-d"),
        # Older Anthropic naming (version digits BEFORE family) — we don't
        # try to invent a version, just surface the family.
        ("claude-3-5-sonnet-20241022", "sonnet"),
    ],
)
async def test_model_column_renders_short_form(
    tmp_path, model, expected_cell
):
    """Exercise the private _short_model helper end-to-end by checking
    that the rendered Model column contains the expected short form."""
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
    pre = text.split("<pre>", 1)[1].split("</pre>", 1)[0]
    probe_row = pre.split("\n")[2]  # header + sep + first agent row
    assert expected_cell in probe_row, (
        f"model={model!r}: expected {expected_cell!r} in row {probe_row!r}"
    )


async def test_status_column_widths_are_uniform(six_agents):
    """All body rows must share the header's width — otherwise the table
    looks ragged in Telegram's <pre>."""
    msg = _StubMessage(chat_id=-1001234567890)
    await handle_status(
        message=msg,  # type: ignore[arg-type]
        agent_name="cartman_cto",
        session_store=None,
        hot=None,
        active_tasks=None,
    )
    text = msg.sent[0][0]
    pre = text.split("<pre>", 1)[1].split("</pre>", 1)[0]
    rows = pre.split("\n")
    header_len = len(rows[0])
    assert len(rows[1]) == header_len  # separator
    for i, row in enumerate(rows[2:], start=2):
        # Allow trailing-space variance from f-string padding to be absent —
        # we only care the prefix up to the COLD column is laid out.
        assert (
            len(row.rstrip()) <= header_len
        ), f"row {i} wider than header ({len(row.rstrip())} > {header_len}): {row!r}"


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
