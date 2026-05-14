"""Build MCP server configurations passed to claude-agent-sdk.

Built-in server
---------------
``telegram_sender`` — exposes the ``telegram_send_file`` tool so the agent
can send files directly to Telegram without writing helper scripts.
The bot token is injected at runtime via the TELEGRAM_BOT_TOKEN env var.

Custom servers
--------------
Add entries to ``_EXTRA_REGISTRY`` and reference them by name in
agents.json under ``mcp_servers``.
"""
from __future__ import annotations

import sys
from pathlib import Path

from claude_agent.logging_setup import get_logger

log = get_logger("tools.mcp")

# Project root — two levels up from this file (src/claude_agent/tools/mcp_setup.py)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_MCP_SERVERS_DIR = _PROJECT_ROOT / "src" / "claude_agent" / "mcp_servers"
_SENDER_SCRIPT = str(_MCP_SERVERS_DIR / "telegram_sender.py")
_DISPATCH_SCRIPT = str(_MCP_SERVERS_DIR / "agent_dispatch.py")
_TASKS_SCRIPT = str(_MCP_SERVERS_DIR / "task_queue.py")

# Extra user-defined servers (add your own here)
_REGISTRY: dict[str, dict] = {
    # "my_server": {"command": "node", "args": ["/path/to/server.js"]},
}


def build_mcp_servers(
    names: list[str] | None,
    *,
    bot_token: str | None = None,
    agent_name: str | None = None,
    dispatch_url: str | None = None,
    dispatch_token: str | None = None,
) -> dict[str, dict] | None:
    """Resolve agent-config MCP names into the dict form Claude SDK accepts.

    ``bot_token`` is injected into the telegram_sender env so it can call
    the Telegram Bot API without reading config files itself.

    ``agent_name`` / ``dispatch_url`` / ``dispatch_token`` are forwarded into
    the ``agent_dispatch`` stdio server's environment so it knows (a) which
    URL to hit, (b) optional auth, and (c) the calling agent's name to put
    into the ``from_agent`` field. ``dispatch_url`` defaults to
    ``http://127.0.0.1:9090/internal/dispatch`` inside the MCP subprocess if
    not provided here.

    The ``task_queue`` server (read-only window into ``data/gateway.db``)
    reuses ``dispatch_token`` as ``TASKS_TOKEN`` — both endpoints live on
    the same localhost aiohttp app and the shared secret avoids wiring a
    second config knob.

    Returns None when there are no valid entries — Claude SDK treats
    ``mcp_servers=None`` as "no extra servers".
    """
    if not names:
        return None

    # Build the full registry on each call so bot_token / agent_name are
    # always fresh. _REGISTRY holds user-defined extras; built-in servers
    # are added here.
    dispatch_env = {
        "DISPATCH_FROM": agent_name or "unknown",
    }
    if dispatch_url:
        dispatch_env["DISPATCH_URL"] = dispatch_url
    if dispatch_token:
        dispatch_env["DISPATCH_TOKEN"] = dispatch_token

    # /internal/tasks lives on the same aiohttp app as /internal/dispatch,
    # so we derive the tasks URL from the dispatch URL when the caller
    # passed one. Falling back to the default localhost port matches the
    # in-process default in api/server.py.
    if dispatch_url:
        tasks_url = dispatch_url.replace("/internal/dispatch", "/internal/tasks")
    else:
        tasks_url = "http://127.0.0.1:9090/internal/tasks"
    tasks_env = {"TASKS_URL": tasks_url}
    if dispatch_token:
        tasks_env["TASKS_TOKEN"] = dispatch_token

    registry: dict[str, dict] = {
        "telegram_sender": {
            "command": sys.executable,   # same Python interpreter as gateway
            "args": [_SENDER_SCRIPT],
            "env": {"TELEGRAM_BOT_TOKEN": bot_token or ""},
        },
        "agent_dispatch": {
            "command": sys.executable,
            "args": [_DISPATCH_SCRIPT],
            "env": dispatch_env,
        },
        "task_queue": {
            "command": sys.executable,
            "args": [_TASKS_SCRIPT],
            "env": tasks_env,
        },
        **_REGISTRY,
    }

    out: dict[str, dict] = {}
    for raw in names:
        key = raw.strip().lower()
        if key in registry:
            out[key] = registry[key]
        else:
            log.warning("unknown_mcp_server", name=raw)

    return out or None
