"""POST /internal/dispatch — bridge for stdio MCP subprocesses.

Migrated from ``runner/dispatch_server.py``. The MCP server
(``mcp_servers/agent_dispatch.py``) cannot reach the gateway's asyncio
state directly because it runs as a child process spawned by Claude SDK,
so it POSTs here. We re-validate the payload, then call
:func:`claude_agent.runner.dispatch_handler.dispatch_turn`, which:

* creates a Task row (``pending``)
* enqueues a closure on the target agent's PerChatQueue
* worker transitions Task → ``in_progress`` → ``done``/``failed``
"""
from __future__ import annotations

import json

from aiohttp import web

from claude_agent.logging_setup import get_logger
from claude_agent.runner.agent_registry import AgentRegistry
from claude_agent.runner.dispatch_handler import dispatch_turn

log = get_logger("api.dispatch")


_AUTH_HEADER = "X-Dispatch-Token"


def _bad(message: str, *, status: int = 400, extra: dict | None = None) -> web.Response:
    body: dict = {"ok": False, "error": message}
    if extra:
        body.update(extra)
    return web.json_response(body, status=status)


async def handle(request: web.Request) -> web.Response:
    expected_token: str = request.app["dispatch_token"]
    if expected_token:
        if request.headers.get(_AUTH_HEADER, "") != expected_token:
            return _bad("unauthorized", status=401)

    try:
        body = await request.json()
    except json.JSONDecodeError:
        return _bad("invalid JSON")

    target = (body.get("agent") or "").strip()
    message = (body.get("message") or "").strip()
    from_agent = (body.get("from_agent") or "unknown").strip() or "unknown"
    if not target:
        return _bad("agent is required", extra={"available": AgentRegistry.names()})
    if not message:
        return _bad("message is required")

    try:
        chat_id = int(body.get("chat_id"))
    except (TypeError, ValueError):
        return _bad("chat_id must be an integer")

    thread_raw = body.get("thread_id")
    if thread_raw in (None, "", 0, "0"):
        thread_id = None
    else:
        try:
            thread_id = int(thread_raw)
        except (TypeError, ValueError):
            return _bad("thread_id must be an integer or null")

    result = await dispatch_turn(
        target_agent=target,
        message=message,
        chat_id=chat_id,
        thread_id=thread_id,
        from_agent=from_agent,
    )
    status = (
        200
        if result.get("ok")
        else 404
        if "not registered" in result.get("error", "")
        else 400
    )
    return web.json_response(result, status=status)


def register(app: web.Application) -> None:
    app.router.add_post("/internal/dispatch", handle)
