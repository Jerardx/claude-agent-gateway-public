"""In-memory registry of running agents.

Inter-agent dispatch (the MCP ``dispatch_to_agent`` tool) needs to deliver a
synthetic turn into a SIBLING agent's chat queue. The MCP server is a separate
stdio subprocess — it cannot reach into the gateway's asyncio data structures
directly. So we expose them via this small singleton: when an agent boots in
:func:`claude_agent.bot.app.run_agent`, it registers itself here; a thin HTTP
dispatcher reads the registry and enqueues work on the right agent.

The registry deliberately holds **references**, not snapshots — so per-chat
queue depth, active tasks, session storage and the agent's bot stay live.

Singleton because there is one gateway process per ClaudeAgent installation;
agents come and go inside it, but the registry itself is process-wide.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from claude_agent.logging_setup import get_logger

if TYPE_CHECKING:  # pragma: no cover — avoid circular import at runtime
    from aiogram import Bot

    from claude_agent.memory.hot import HotMemory
    from claude_agent.runner.active_tasks import ActiveTasks
    from claude_agent.runner.chat_queue import PerChatQueue
    from claude_agent.runner.sessions import SessionStore
    from claude_agent.settings import AgentConfig, Settings

log = get_logger("runner.registry")


@dataclass
class AgentHandle:
    """Everything dispatch needs to inject a turn into a target agent.

    All fields point at the **live** objects used by that agent's normal
    aiogram pipeline — re-using them keeps the turn behaviour identical to a
    regular user message (same session, same memory file, same /stop hooks).
    """

    name: str
    bot: "Bot"
    cfg: "AgentConfig"
    settings: "Settings"
    chat_queue: "PerChatQueue"
    hot: "HotMemory"
    session_store: "SessionStore"
    active_tasks: "ActiveTasks"
    bot_id: int
    bot_username: str | None


class AgentRegistry:
    """Process-global registry. Thread- and asyncio-safe."""

    _agents: dict[str, AgentHandle] = {}
    _lock = asyncio.Lock()

    @classmethod
    async def register(cls, handle: AgentHandle) -> None:
        async with cls._lock:
            existing = cls._agents.get(handle.name)
            if existing is not None and existing.bot_id != handle.bot_id:
                # Re-registration with a different bot — log loudly so a typo
                # in agents.json doesn't silently shadow a running agent.
                log.warning(
                    "agent_re_register_different_bot",
                    agent=handle.name,
                    old_bot_id=existing.bot_id,
                    new_bot_id=handle.bot_id,
                )
            cls._agents[handle.name] = handle
            log.info(
                "agent_registered",
                agent=handle.name,
                bot_id=handle.bot_id,
                bot_username=handle.bot_username,
            )

    @classmethod
    async def unregister(cls, name: str) -> None:
        async with cls._lock:
            cls._agents.pop(name, None)
        log.info("agent_unregistered", agent=name)

    @classmethod
    def get(cls, name: str) -> AgentHandle | None:
        """Non-async read — handles are cheap and the dict is rarely mutated.

        Returning the handle by reference is intentional: callers want the
        *current* chat_queue/hot/session_store, not a snapshot from registration
        time.
        """
        return cls._agents.get(name)

    @classmethod
    def names(cls) -> list[str]:
        return sorted(cls._agents.keys())
