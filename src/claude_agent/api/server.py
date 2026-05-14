"""Single aiohttp app for the gateway's HTTP surface.

Replaces the previous ``runner/dispatch_server.py``. Same port, but now
also serves ``/api/tasks/*`` and ``/api/agents`` for Mini App. The whole
server still binds to ``127.0.0.1`` only — Mini App reaches it over a
tunnel (Cloudflare / ngrok) the operator sets up locally.

Why one server, not two: aiohttp middlewares and ``app["…"]`` storage
already give us the per-route auth split we need. Two servers would mean
two ports, two startup paths, and twice the chance of getting confused.
"""
from __future__ import annotations

from aiohttp import web

from claude_agent.api.auth import telegram_auth_middleware
from claude_agent.api.routes import (
    agents,
    dispatch,
    health,
    internal_tasks,
    tasks as tasks_routes,
)
from claude_agent.logging_setup import get_logger
from claude_agent.settings import GatewaySection
from claude_agent.tasks.service import TaskService

log = get_logger("api.server")


def build_app(
    *,
    task_service: TaskService | None,
    dispatch_token: str = "",
    webapp_bot_token: str = "",
) -> web.Application:
    """Assemble the aiohttp app. Callers wire dependencies via app[...]."""
    app = web.Application(middlewares=[telegram_auth_middleware])

    # Shared dependencies — handlers read these from app[...]. Keeps handlers
    # importable in tests without globals.
    app["task_service"] = task_service
    app["dispatch_token"] = dispatch_token
    app["webapp_bot_token"] = webapp_bot_token

    health.register(app)
    dispatch.register(app)
    if task_service is not None:
        tasks_routes.register(app)
        # /internal/tasks/* — same TaskService, but for MCP servers running
        # as stdio subprocesses (no Mini App initData available to them).
        # Skipped when the task subsystem is disabled entirely.
        internal_tasks.register(app)
    agents.register(app)

    return app


async def start_api_server(
    cfg: GatewaySection,
    *,
    task_service: TaskService | None,
    webapp_bot_token: str = "",
) -> web.AppRunner | None:
    """Start the HTTP server bound to localhost.

    Returns ``None`` (no-op) when ``gateway.webhook_enabled=false`` — so
    existing installations that don't use dispatch keep working unchanged.
    """
    if not cfg.webhook_enabled:
        log.info("api_server_disabled (gateway.webhook_enabled=false)")
        return None

    app = build_app(
        task_service=task_service,
        dispatch_token=(cfg.webhook_token or "").strip(),
        webapp_bot_token=webapp_bot_token,
    )

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="127.0.0.1", port=cfg.webhook_port)
    try:
        await site.start()
    except OSError as e:
        log.error(
            "api_server_bind_failed",
            host="127.0.0.1",
            port=cfg.webhook_port,
            error=str(e),
        )
        await runner.cleanup()
        return None

    log.info(
        "api_server_started",
        host="127.0.0.1",
        port=cfg.webhook_port,
        tasks_enabled=task_service is not None,
        webapp_auth=bool(webapp_bot_token),
        dispatch_auth=("token" if cfg.webhook_token else "none-localhost-only"),
    )
    return runner


async def stop_api_server(runner: web.AppRunner | None) -> None:
    if runner is None:
        return
    try:
        await runner.cleanup()
    except Exception as e:  # noqa: BLE001
        log.warning("api_server_stop_failed", error=str(e))
