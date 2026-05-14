"""``/internal/tasks/*`` — read-only task queue access for MCP servers.

These routes live alongside ``/internal/dispatch`` and follow the same
auth pattern: they're skipped by ``telegram_auth_middleware`` (see
``api/auth.py``) because they're reachable only over localhost, and
guarded by the same ``X-Dispatch-Token`` header (or no token at all
when ``gateway.webhook_token`` is empty — localhost binding is the
defence in that case).

Why a separate ``/internal/*`` family instead of reusing ``/api/tasks``:
``/api/tasks`` is auth'd against Mini App ``initData`` (Telegram WebApp
signing). MCP servers don't have an ``initData`` blob — they run as
stdio subprocesses on the same box. Adding a parallel auth branch to
the public route would muddle the responsibilities; a sibling internal
route keeps "operator-side via Mini App" and "agent-side via MCP"
cleanly separate.

Endpoints (all GET):

* ``GET /internal/tasks``            — list, with filters and optional summary
* ``GET /internal/tasks/{task_id}``  — one task + its audit events
* ``GET /internal/tasks/summary``    — per-agent status breakdown
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from claude_agent.api.schemas import TaskEventOut, TaskOut
from claude_agent.logging_setup import get_logger
from claude_agent.tasks.models import TaskStatus
from claude_agent.tasks.service import TaskService

log = get_logger("api.internal_tasks")

_AUTH_HEADER = "X-Dispatch-Token"


def _check_token(request: web.Request) -> web.Response | None:
    """Return a 401 response if the token is required and missing/wrong.

    When ``app["dispatch_token"]`` is empty we run unauthenticated —
    matches the dispatch route's behaviour and acknowledges that the
    server binds to 127.0.0.1 only.
    """
    expected: str = request.app.get("dispatch_token", "") or ""
    if not expected:
        return None
    if request.headers.get(_AUTH_HEADER, "") != expected:
        return web.json_response(
            {"ok": False, "error": "unauthorized"}, status=401
        )
    return None


def _parse_status(raw: str | None) -> TaskStatus | None:
    if not raw:
        return None
    try:
        return TaskStatus(raw)
    except ValueError as e:
        raise web.HTTPBadRequest(
            text=f'{{"ok": false, "error": "unknown status \'{raw}\' '
            f'(allowed: {[s.value for s in TaskStatus]})"}}',
            content_type="application/json",
        ) from e


def _parse_since(raw: str | None) -> datetime | None:
    """Accept ISO 8601 with or without a trailing ``Z``. Anything else 400s.

    We default ``Z``-suffixed strings to UTC because that's what Anthropic
    SDK / Telegram both use as the wire format; if a caller sends a naive
    datetime it stays naive but the SQL comparison still works against
    the ISO strings we store.
    """
    if not raw:
        return None
    txt = raw.strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(txt)
    except ValueError as e:
        raise web.HTTPBadRequest(
            text=(
                '{"ok": false, "error": "since must be ISO 8601 '
                "(e.g. 2026-05-13T00:00:00Z)\"}"
            ),
            content_type="application/json",
        ) from e


async def list_tasks(request: web.Request) -> web.Response:
    """List + optional summary in one endpoint.

    Filters: ``agent``, ``status``, ``created_by``, ``since``,
    ``limit`` (≤ 200), ``offset``. Pass ``summary=true`` to get
    ``{"by_status": {...}, "total": N}`` instead of items — useful for
    "how many failed today?" without dragging full task rows over.
    """
    if (err := _check_token(request)) is not None:
        return err
    svc: TaskService = request.app["task_service"]

    qs = request.query
    agent = qs.get("agent") or None
    status = _parse_status(qs.get("status"))
    created_by = qs.get("created_by") or None
    since = _parse_since(qs.get("since"))
    summary_only = qs.get("summary", "").lower() in {"1", "true", "yes"}
    try:
        limit = min(int(qs.get("limit", "20")), 200)
        offset = max(int(qs.get("offset", "0")), 0)
    except ValueError:
        return web.json_response(
            {"ok": False, "error": "limit/offset must be integers"}, status=400
        )

    if summary_only:
        # Single aggregate query when caller doesn't want item bodies.
        # Re-uses summary_by_agent then flattens — caller asked about a
        # specific filter slice, so one set of counters is more useful
        # than per-agent breakdown.
        per_agent = await svc.summary_by_agent(
            agent=agent, created_by=created_by, since=since
        )
        by_status: dict[str, int] = {s.value: 0 for s in TaskStatus}
        total = 0
        for bucket in per_agent.values():
            for k, v in bucket.items():
                if k == "total":
                    continue
                by_status[k] = by_status.get(k, 0) + v
                total += v
        # If a status filter was supplied, the SQL above DIDN'T narrow by
        # status (summary_by_agent ignores it on purpose so the totals
        # break down across all states). Apply it now post-hoc.
        if status is not None:
            count_only = by_status.get(status.value, 0)
            return web.json_response(
                {"total": count_only, "by_status": {status.value: count_only}}
            )
        return web.json_response({"total": total, "by_status": by_status})

    rows = await svc.list(
        agent=agent,
        status=status,
        created_by=created_by,
        since=since,
        limit=limit,
        offset=offset,
    )
    total = await svc.count(
        agent=agent, status=status, created_by=created_by, since=since
    )
    return web.json_response(
        {
            "items": [TaskOut.of(t).model_dump() for t in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


async def get_task(request: web.Request) -> web.Response:
    if (err := _check_token(request)) is not None:
        return err
    svc: TaskService = request.app["task_service"]

    try:
        task_id = int(request.match_info["task_id"])
    except (KeyError, ValueError):
        return web.json_response(
            {"ok": False, "error": "invalid task_id"}, status=400
        )

    task = await svc.get(task_id)
    if task is None:
        return web.json_response(
            {"ok": False, "error": "task not found"}, status=404
        )
    events = await svc.events_for(task_id)
    return web.json_response(
        {
            "task": TaskOut.of(task).model_dump(),
            "events": [TaskEventOut.of(e).model_dump() for e in events],
        }
    )


async def summary(request: web.Request) -> web.Response:
    """Per-agent status breakdown across the registry.

    Returns ``{agent_name: {pending: N, in_progress: M, done: K, ...,
    total: T}}``. Agents that have never had a task at all are simply
    absent from the dict — caller can union with their known agent list
    if they want a "no tasks ever" indicator.

    Filters: ``agent`` (narrow to one), ``created_by`` (e.g. only tasks
    you yourself dispatched), ``since`` (created at or after).
    """
    if (err := _check_token(request)) is not None:
        return err
    svc: TaskService = request.app["task_service"]

    qs = request.query
    agent = qs.get("agent") or None
    created_by = qs.get("created_by") or None
    try:
        since = _parse_since(qs.get("since"))
    except web.HTTPBadRequest:
        raise

    data = await svc.summary_by_agent(
        agent=agent, created_by=created_by, since=since
    )
    # Ensure every bucket has every status key so the consumer can render
    # a stable table without coalescing None → 0.
    normalised: dict[str, dict[str, int]] = {}
    all_keys = [s.value for s in TaskStatus]
    for name, bucket in data.items():
        normalised[name] = {k: int(bucket.get(k, 0)) for k in all_keys}
        normalised[name]["total"] = int(bucket.get("total", 0))
    # Generation timestamp helps the caller cache/age the result.
    return web.json_response(
        {
            "summary": normalised,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
    )


def register(app: web.Application) -> None:
    """Wire all three internal task routes into the aiohttp app.

    Safe to skip when no TaskService is installed — caller should gate
    on ``task_service is not None`` (mirrors the public route's
    registration in :mod:`claude_agent.api.server`).
    """
    app.router.add_get("/internal/tasks", list_tasks)
    app.router.add_get("/internal/tasks/summary", summary)
    app.router.add_get("/internal/tasks/{task_id}", get_task)


__all__ = ["register"]


def _silence_unused(_: Any) -> None:  # pragma: no cover
    """Keep ``TaskEventOut`` referenced for static analysis when summary
    routes don't surface events directly."""
    return None


_silence_unused(TaskEventOut)
