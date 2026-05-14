"""TaskStore / TaskService filter and aggregate extensions.

The ``task_queue`` MCP server exposes filters ``created_by`` and ``since``
plus a per-agent ``summary_by_agent`` aggregate. Those are new in the
store/service; lock the behaviour here so future refactors that quietly
break filtering surface as failing tests, not silently-wrong dashboards.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from claude_agent.tasks.models import TaskStatus
from claude_agent.tasks.service import TaskService
from claude_agent.tasks.store import TaskStore


@pytest.fixture
async def svc(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    await store.init()
    return TaskService(store)


async def _make(svc: TaskService, **kw):
    """Tiny task-creator wrapper. Defaults give a clean pending task in
    cartman_cto's queue from operator."""
    return await svc.create(
        title=kw.get("title", "test"),
        agent=kw.get("agent", "kyle_research"),
        created_by=kw.get("created_by", "operator"),
        description=kw.get("description"),
    )


async def test_list_filters_by_created_by(svc):
    a = await _make(svc, created_by="operator")
    b = await _make(svc, created_by="cartman_cto")
    c = await _make(svc, created_by="cartman_cto")

    operator_rows = await svc.list(created_by="operator")
    cartman_rows = await svc.list(created_by="cartman_cto")
    assert [t.id for t in operator_rows] == [a.id]
    assert sorted(t.id for t in cartman_rows) == sorted([b.id, c.id])

    # count() must honour the same filter so the listing's "total" stays
    # consistent with the paginated body.
    assert await svc.count(created_by="operator") == 1
    assert await svc.count(created_by="cartman_cto") == 2


async def test_list_filters_by_since(svc):
    """``since`` is inclusive: tasks created exactly at the cutoff appear,
    older ones don't. We rely on isoformat-string comparison underneath —
    verify the boundary behaves."""
    # Three tasks with monotonic creation times (svc.create stamps "now").
    t1 = await _make(svc)
    t2 = await _make(svc)
    t3 = await _make(svc)

    # Cutoff just before t2 — should include t2 and t3, exclude t1.
    cutoff = t2.created_at - timedelta(microseconds=1)
    after = await svc.list(since=cutoff)
    assert sorted(t.id for t in after) == sorted([t2.id, t3.id])

    # In the future = nothing
    future = await svc.list(since=datetime.now(timezone.utc) + timedelta(hours=1))
    assert future == []

    # Far past = everything
    everything = await svc.list(since=datetime(2000, 1, 1, tzinfo=timezone.utc))
    assert sorted(t.id for t in everything) == sorted([t1.id, t2.id, t3.id])


async def test_filters_combine_with_and(svc):
    """All filters AND together — narrow by created_by AND status."""
    a = await _make(svc, agent="kyle_research", created_by="operator")
    await _make(svc, agent="kyle_research", created_by="cartman_cto")
    await svc.mark_in_progress(a.id, actor="kyle_research")

    rows = await svc.list(
        agent="kyle_research",
        status=TaskStatus.IN_PROGRESS,
        created_by="operator",
    )
    assert [t.id for t in rows] == [a.id]


async def test_summary_by_agent_groups_correctly(svc):
    """Per-agent breakdown: each bucket has one entry per observed status
    plus a "total" field."""
    a = await _make(svc, agent="kyle_research")
    b = await _make(svc, agent="kyle_research")
    c = await _make(svc, agent="stan_copy")
    await svc.mark_in_progress(a.id, actor="kyle_research")
    await svc.mark_done(a.id, actor="kyle_research", result_text="ok")
    await svc.mark_in_progress(b.id, actor="kyle_research")

    out = await svc.summary_by_agent()
    assert out["kyle_research"]["done"] == 1
    assert out["kyle_research"]["in_progress"] == 1
    assert out["kyle_research"]["total"] == 2
    assert out["stan_copy"]["pending"] == 1
    assert out["stan_copy"]["total"] == 1

    # Filter by created_by — operator-created only.
    out_filtered = await svc.summary_by_agent(created_by="operator")
    # All three were created with default "operator" → same as unfiltered.
    assert out_filtered["kyle_research"]["total"] == 2
    assert out_filtered["stan_copy"]["total"] == 1

    # Filter by an unknown creator — empty result, not None / KeyError.
    assert await svc.summary_by_agent(created_by="ghost") == {}

    # _ = c  # keep the reference so static analysis doesn't flag it
    assert c.id is not None


async def test_summary_by_agent_narrowed_to_one(svc):
    """``agent='X'`` returns ONLY X's bucket — used by tasks_summary when
    the orchestrator only cares about a specific agent."""
    await _make(svc, agent="kyle_research")
    await _make(svc, agent="stan_copy")

    only_kyle = await svc.summary_by_agent(agent="kyle_research")
    assert set(only_kyle.keys()) == {"kyle_research"}
    assert only_kyle["kyle_research"]["total"] == 1
