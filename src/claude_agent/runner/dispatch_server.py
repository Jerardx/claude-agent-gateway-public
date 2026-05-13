"""Local HTTP endpoint that lets stdio MCP subprocesses reach the gateway.

The MCP server (``mcp_servers/agent_dispatch.py``) runs as a child process
spawned by Claude Code SDK. It speaks only JSON-RPC over stdio with the SDK
and has no native channel back into our asyncio loop. To bridge them we run
a tiny aiohttp server bound to **127.0.0.1 only** and POST dispatch payloads
from the MCP into it.

Endpoint: ``POST /internal/dispatch``
    Body: ``{"agent": str, "message": str, "chat_id": int,
              "thread_id": int|null, "from_agent": str}``
    Auth: optional ``X-Dispatch-Token: <token>`` header, value compared to
          ``gateway.webhook_token`` from agents.json. If the config token is
          empty, requests are allowed without auth (localhost is the line
          of defense). If non-empty, the header MUST match.

Health: ``GET /healthz`` returns 200 with JSON listing registered agents.

The port is taken from ``gateway.webhook_port`` in agents.json (default
9090). ``webhook_enabled=false`` short-circuits start_dispatch_server()
into a no-op so existing installs keep working unchanged.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from aiohttp import web

from claude_agent.logging_setup import get_logger
from claude_agent.runner.agent_registry import AgentRegistry
from claude_agent.runner.dispatch_handler import dispatch_turn
from claude_agent.settings import GatewaySection

log = get_logger("runner.dispatch_server")


_AUTH_HEADER = "X-Dispatch-Token"


def _bad_request(message: str, *, status: int = 400, extra: dict | None = None) -> web.Response:
    payload: dict[str, Any] = {"ok": False, "error": message}
    if extra:
        payload.update(extra)
    return web.json_response(payload, status=status)


async def _handle_dispatch(request: web.Request) -> web.Response:
    expected_token: str = request.app["dispatch_token"]
    if expected_token:
        got = request.headers.get(_AUTH_HEADER, "")
        if got != expected_token:
            return _bad_request("unauthorized", status=401)

    try:
        body = await request.json()
    except json.JSONDecodeError:
        return _bad_request("invalid JSON")

    target = (body.get("agent") or "").strip()
    message = (body.get("message") or "").strip()
    from_agent = (body.get("from_agent") or "unknown").strip() or "unknown"

    if not target:
        return _bad_request("agent is required", extra={"available": AgentRegistry.names()})
    if not message:
        return _bad_request("message is required")

    try:
        chat_id = int(body.get("chat_id"))
    except (TypeError, ValueError):
        return _bad_request("chat_id must be an integer")

    thread_raw = body.get("thread_id")
    thread_id: int | None
    if thread_raw in (None, "", 0, "0"):
        thread_id = None
    else:
        try:
            thread_id = int(thread_raw)
        except (TypeError, ValueError):
            return _bad_request("thread_id must be an integer or null")

    result = await dispatch_turn(
        target_agent=target,
        message=message,
        chat_id=chat_id,
        thread_id=thread_id,
        from_agent=from_agent,
    )
    status = 200 if result.get("ok") else 404 if "not registered" in result.get("error", "") else 400
    return web.json_response(result, status=status)


async def _handle_health(_: web.Request) -> web.Response:
    return web.json_response(
        {"ok": True, "agents": AgentRegistry.names()},
        status=200,
    )


def _build_app(*, token: str) -> web.Application:
    app = web.Application()
    app["dispatch_token"] = token
    app.router.add_post("/internal/dispatch", _handle_dispatch)
    app.router.add_get("/healthz", _handle_health)
    return app


async def start_dispatch_server(cfg: GatewaySection) -> web.AppRunner | None:
    """Spin up the localhost HTTP bridge for inter-agent dispatch.

    Returns the running ``AppRunner`` (so the caller can shut it down on
    SIGTERM), or ``None`` if ``webhook_enabled=False`` in agents.json.
    """
    if not cfg.webhook_enabled:
        log.info("dispatch_server_disabled (gateway.webhook_enabled=false)")
        return None

    token = (cfg.webhook_token or "").strip()
    app = _build_app(token=token)
    runner = web.AppRunner(app)
    await runner.setup()
    # 127.0.0.1 ONLY — never expose to LAN/Internet. The MCP subprocess on
    # the same machine has access; nothing else does.
    site = web.TCPSite(runner, host="127.0.0.1", port=cfg.webhook_port)
    try:
        await site.start()
    except OSError as e:
        log.error(
            "dispatch_server_bind_failed",
            host="127.0.0.1",
            port=cfg.webhook_port,
            error=str(e),
        )
        await runner.cleanup()
        return None

    log.info(
        "dispatch_server_started",
        host="127.0.0.1",
        port=cfg.webhook_port,
        auth=("token" if token else "none-localhost-only"),
    )
    return runner


async def stop_dispatch_server(runner: web.AppRunner | None) -> None:
    if runner is None:
        return
    try:
        await runner.cleanup()
    except Exception as e:  # noqa: BLE001
        log.warning("dispatch_server_stop_failed", error=str(e))


# ── Helper for tests / debug: call dispatch_turn without HTTP ─────────────


async def call_locally(
    *,
    target_agent: str,
    message: str,
    chat_id: int,
    thread_id: int | None = None,
    from_agent: str = "test",
) -> dict:
    """Bypass HTTP — useful for unit tests of inter-agent dispatch."""
    return await dispatch_turn(
        target_agent=target_agent,
        message=message,
        chat_id=chat_id,
        thread_id=thread_id,
        from_agent=from_agent,
    )


__all__ = ["start_dispatch_server", "stop_dispatch_server", "call_locally"]


# Re-export for clarity.
_ = asyncio
