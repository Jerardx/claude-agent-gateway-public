"""Liveness probe — no auth, no side effects."""
from __future__ import annotations

from aiohttp import web

from claude_agent.runner.agent_registry import AgentRegistry


async def handle(_: web.Request) -> web.Response:
    return web.json_response(
        {"ok": True, "agents": AgentRegistry.names()},
        status=200,
    )


def register(app: web.Application) -> None:
    app.router.add_get("/healthz", handle)
