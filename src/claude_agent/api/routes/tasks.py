"""REST endpoints for the task queue.

All under ``/api/tasks/*`` and protected by the Telegram WebApp initData
middleware (see :mod:`api.auth`). The service layer enforces state
transitions; this module only translates HTTP ↔ Python.
"""
from __future__ import annotations

import json
from typing import Any

from aiohttp import web
from pydantic import ValidationError

from claude_agent.api.schemas import (
    TaskCreateIn,
    TaskEventOut,
    TaskOut,
    TaskPatchIn,
)
from claude_agent.logging_setup import get_logger
from claude_agent.runner.agent_registry import AgentRegistry
from claude_agent.runner.dispatch_handler import dispatch_turn
from claude_agent.tasks.models import TaskStatus
from claude_agent.tasks.service import TaskService

log = get_logger("api.tasks")


def _err(msg: str, *, status: int = 400, extra: dict | None = None) -> web.Response:
    body: dict[str, Any] = {"ok": False, "error": msg}
    if extra:
        body.update(extra)
    return web.json_response(body, status=status)


async def list_tasks(request: web.Request) -> web.Response:
    svc: TaskService = request.app["task_service"]

    qs = request.query
    agent = qs.get("agent") or None
    status_raw = qs.get("status") or None
    try:
        status = TaskStatus(status_raw) if status_raw else None
    except ValueError:
        return _err(
            f"unknown status '{status_raw}' (allowed: {[s.value for s in TaskStatus]})"
        )
    try:
        limit = min(int(qs.get("limit", "50")), 200)
        offset = max(int(qs.get("offset", "0")), 0)
    except ValueError:
        return _err("limit/offset must be integers")

    rows = await svc.list(agent=agent, status=status, limit=limit, offset=offset)
    total = await svc.count(agent=agent, status=status)
    return web.json_response(
        {
            "items": [TaskOut.of(t).model_dump() for t in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


async def get_task(request: web.Request) -> web.Response:
    svc: TaskService = request.app["task_service"]
    try:
        task_id = int(request.match_info["task_id"])
    except (KeyError, ValueError):
        return _err("invalid task_id")

    task = await svc.get(task_id)
    if task is None:
        return _err("task not found", status=404)
    events = await svc.events_for(task_id)
    return web.json_response(
        {
            "task": TaskOut.of(task).model_dump(),
            "events": [TaskEventOut.of(e).model_dump() for e in events],
        }
    )


async def create_task(request: web.Request) -> web.Response:
    """Create a task and dispatch it immediately.

    ``created_by`` is taken from the validated initData user (we don't
    trust the request body for identity). The new task is dispatched as
    soon as it's persisted so the agent picks it up without polling.
    """
    svc: TaskService = request.app["task_service"]
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        return _err("invalid JSON")
    try:
        body = TaskCreateIn(**payload)
    except ValidationError as e:
        return _err("validation failed", extra={"details": e.errors()})

    if AgentRegistry.get(body.agent) is None:
        return _err(
            f"agent '{body.agent}' not registered",
            status=404,
            extra={"available": AgentRegistry.names()},
        )

    tg_user = request.get("tg_user") or {}
    created_by = (
        f"tg:{tg_user.get('id')}"
        if tg_user.get("id")
        else "operator"
    )

    task = await svc.create(
        title=body.title,
        agent=body.agent,
        description=body.description,
        priority=body.priority,
        created_by=created_by,
        chat_id=body.chat_id,
        thread_id=body.thread_id,
        timeout_sec=body.timeout_sec,
        notify_on_done=True,
    )

    # Kick the agent right away (B2 dispatch flow, see architecture docs).
    if body.chat_id is not None:
        try:
            await dispatch_turn(
                target_agent=body.agent,
                message=body.description or body.title,
                chat_id=body.chat_id,
                thread_id=body.thread_id,
                from_agent="api",
                task_id=task.id,
            )
        except Exception as e:  # noqa: BLE001
            # The task row already exists; surface the error but don't 500.
            log.warning("auto_dispatch_after_create_failed", task_id=task.id, error=str(e))

    return web.json_response({"task": TaskOut.of(task).model_dump()}, status=201)


async def patch_task(request: web.Request) -> web.Response:
    """For v1 the only mutation is ``action: cancel``."""
    svc: TaskService = request.app["task_service"]
    try:
        task_id = int(request.match_info["task_id"])
    except (KeyError, ValueError):
        return _err("invalid task_id")
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        return _err("invalid JSON")
    try:
        body = TaskPatchIn(**payload)
    except ValidationError as e:
        return _err("validation failed", extra={"details": e.errors()})

    tg_user = request.get("tg_user") or {}
    actor = f"tg:{tg_user.get('id')}" if tg_user.get("id") else "operator"

    if body.action == "cancel":
        try:
            task = await svc.cancel(task_id, actor=actor)
        except LookupError:
            return _err("task not found", status=404)
        except ValueError as e:
            return _err(str(e), status=409)
        return web.json_response({"task": TaskOut.of(task).model_dump()})

    return _err(f"unknown action '{body.action}' (supported: cancel)")


def register(app: web.Application) -> None:
    app.router.add_get("/api/tasks", list_tasks)
    app.router.add_post("/api/tasks", create_task)
    app.router.add_get("/api/tasks/{task_id}", get_task)
    app.router.add_patch("/api/tasks/{task_id}", patch_task)
