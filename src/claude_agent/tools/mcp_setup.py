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
_SENDER_SCRIPT = str(
    _PROJECT_ROOT / "src" / "claude_agent" / "mcp_servers" / "telegram_sender.py"
)

# Extra user-defined servers (add your own here)
_REGISTRY: dict[str, dict] = {
    # "my_server": {"command": "node", "args": ["/path/to/server.js"]},
}


def build_mcp_servers(
    names: list[str] | None,
    *,
    bot_token: str | None = None,
) -> dict[str, dict] | None:
    """Resolve agent-config MCP names into the dict form Claude SDK accepts.

    ``bot_token`` is injected into the telegram_sender env so it can call
    the Telegram Bot API without reading config files itself.

    Returns None when there are no valid entries — Claude SDK treats
    ``mcp_servers=None`` as "no extra servers".
    """
    if not names:
        return None

    # Build the full registry on each call so bot_token is always fresh.
    # _REGISTRY holds user-defined extras; built-in servers are added here.
    registry: dict[str, dict] = {
        "telegram_sender": {
            "command": sys.executable,   # same Python interpreter as gateway
            "args": [_SENDER_SCRIPT],
            "env": {"TELEGRAM_BOT_TOKEN": bot_token or ""},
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
