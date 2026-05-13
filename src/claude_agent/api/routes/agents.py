"""GET /api/agents — list of agents currently registered in the gateway."""
from __future__ import annotations

from aiohttp import web

from claude_agent.runner.agent_registry import AgentRegistry


async def list_agents(_: web.Request) -> web.Response:
    """Lightweight agent inventory for Mini App.

    We deliberately do NOT expose bot tokens or workspace paths. Only
    enough for the UI to label dropdowns and the dashboard tiles.
    """
    items = []
    for name in AgentRegistry.names():
        h = AgentRegistry.get(name)
        if h is None:
            continue
        items.append(
            {
                "name": name,
                "model": h.cfg.model,
                "bot_username": h.bot_username,
                "permission_mode": h.cfg.permission_mode,
            }
        )
    return web.json_response({"agents": items}, status=200)


def register(app: web.Application) -> None:
    app.router.add_get("/api/agents", list_agents)
