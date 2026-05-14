"""HTTP layer for ``/internal/tasks/*`` — the loopback endpoints the
``task_queue`` MCP server reads. We exercise them through aiohttp's
test client (no real socket needed) and verify:

* token auth gates the routes when configured;
* listing honours each filter we just added to TaskStore;
* the summary endpoint normalises every bucket to all five status keys
  so consumers can render without coalescing.
"""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from claude_agent.api.server import build_app
from claude_agent.tasks.service import TaskService
from claude_agent.tasks.store import TaskStore


@pytest.fixture
async def app_client(tmp_path):
    """aiohttp app with a real (in-memory-ish) SQLite TaskService.

    Token is set explicitly so we can test both authorised and rejected
    requests in the same fixture.
    """
    store = TaskStore(tmp_path / "tasks.db")
    await store.init()
    svc = TaskService(store)

    app = build_app(
        task_service=svc,
        dispatch_token="secret-token",
        webapp_bot_token="",  # not relevant for /internal/* routes
    )
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()
    try:
        yield client, svc
    finally:
        await client.close()


async def _seed(svc: TaskService) -> dict[str, int]:
    """Three tasks in different shapes — return their ids by tag."""
    a = await svc.create(
        title="kyle pending",
        agent="kyle_research",
        created_by="operator",
    )
    b = await svc.create(
        title="kyle in-progress",
        agent="kyle_research",
        created_by="cartman_cto",
    )
    c = await svc.create(
        title="stan pending",
        agent="stan_copy",
        created_by="operator",
    )
    await svc.mark_in_progress(b.id, actor="kyle_research")
    return {"a": a.id, "b": b.id, "c": c.id}


async def test_requires_token_when_configured(app_client):
    """Empty / missing token → 401. ``/internal/dispatch`` follows the
    same rule (see ``api/routes/dispatch.py``); we mirror it here."""
    client, _ = app_client
    resp = await client.get("/internal/tasks")
    assert resp.status == 401
    resp_wrong = await client.get(
        "/internal/tasks", headers={"X-Dispatch-Token": "wrong"}
    )
    assert resp_wrong.status == 401


async def test_listing_with_filters(app_client):
    client, svc = app_client
    ids = await _seed(svc)
    headers = {"X-Dispatch-Token": "secret-token"}

    # Filter: agent + status.
    r = await client.get(
        "/internal/tasks?agent=kyle_research&status=in_progress",
        headers=headers,
    )
    assert r.status == 200
    data = await r.json()
    assert data["total"] == 1
    assert [t["id"] for t in data["items"]] == [ids["b"]]

    # Filter: created_by.
    r = await client.get(
        "/internal/tasks?created_by=cartman_cto", headers=headers
    )
    assert (await r.json())["total"] == 1

    # Summary mode — total + by_status, no items.
    r = await client.get(
        "/internal/tasks?agent=kyle_research&summary=true", headers=headers
    )
    payload = await r.json()
    assert "items" not in payload
    assert payload["total"] == 2
    assert payload["by_status"]["pending"] == 1
    assert payload["by_status"]["in_progress"] == 1


async def test_get_task_returns_audit_events(app_client):
    client, svc = app_client
    ids = await _seed(svc)
    headers = {"X-Dispatch-Token": "secret-token"}

    r = await client.get(f"/internal/tasks/{ids['b']}", headers=headers)
    assert r.status == 200
    payload = await r.json()
    assert payload["task"]["id"] == ids["b"]
    # b was created + then transitioned in_progress → 2 events minimum.
    assert len(payload["events"]) >= 2
    event_types = {e["event_type"] for e in payload["events"]}
    assert "created" in event_types
    assert "status_change" in event_types


async def test_summary_endpoint_normalises_status_keys(app_client):
    """Every agent bucket must carry all five status keys (defaulted to
    0) plus ``total`` — keeps clients from having to coalesce missing
    keys on the wire."""
    client, svc = app_client
    await _seed(svc)
    headers = {"X-Dispatch-Token": "secret-token"}

    r = await client.get("/internal/tasks/summary", headers=headers)
    assert r.status == 200
    data = await r.json()
    summary = data["summary"]
    assert set(summary.keys()) == {"kyle_research", "stan_copy"}
    for bucket in summary.values():
        # All five enum values must be present.
        for k in (
            "pending",
            "in_progress",
            "done",
            "failed",
            "cancelled",
            "total",
        ):
            assert k in bucket, f"missing key {k!r} in bucket {bucket}"


async def test_invalid_since_returns_400(app_client):
    client, _ = app_client
    headers = {"X-Dispatch-Token": "secret-token"}
    r = await client.get(
        "/internal/tasks?since=not-a-date", headers=headers
    )
    assert r.status == 400
