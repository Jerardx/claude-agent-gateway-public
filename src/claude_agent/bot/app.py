"""Per-agent bot runner — one Bot + Dispatcher + memory per agent."""
from __future__ import annotations

import asyncio
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from claude_agent.bot.handlers import agent_picker as agent_picker_handlers
from claude_agent.bot.handlers import bot_management as bot_management_handlers
from claude_agent.bot.handlers import commands as cmd_handlers
from claude_agent.bot.handlers import document as document_handlers
from claude_agent.bot.handlers import photo as photo_handlers
from claude_agent.bot.handlers import reactions as reaction_handlers
from claude_agent.bot.handlers import text as text_handlers
from claude_agent.bot.handlers import voice as voice_handlers
from claude_agent.bot import bot_registry
from claude_agent.bot.middlewares import AllowlistMiddleware
from claude_agent.logging_setup import get_logger
from claude_agent.memory.hot import HotMemory
from claude_agent.memory.warm import WarmMemory
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.agent_registry import AgentHandle, AgentRegistry
from claude_agent.runner.chat_queue import PerChatQueue
from claude_agent.runner.sessions import SessionStore
from claude_agent.settings import AgentConfig, Settings

log = get_logger("bot.app")


def _build_dispatcher(
    allowlist_user_ids: list[int],
    allowlist_group_ids: list[int],
    bot_username: str | None,
    bot_id: int | None,
    group_require_mention: bool = True,
    open_group_ids: list[int] | None = None,
) -> Dispatcher:
    dp = Dispatcher()
    # Build one middleware instance and apply it to both Message and
    # CallbackQuery pipelines so inline-keyboard presses go through the
    # same allowlist as text messages. Otherwise a non-allowlisted
    # group member who can SEE the picker buttons would be free to
    # press them and trigger /stop / /compact / /new on any agent.
    allowlist = AllowlistMiddleware(
        allowed_user_ids=allowlist_user_ids,
        allowed_group_ids=allowlist_group_ids,
        bot_username=bot_username,
        bot_id=bot_id,
        group_require_mention=group_require_mention,
        open_group_ids=open_group_ids,
    )
    dp.message.middleware(allowlist)
    dp.callback_query.middleware(allowlist)

    dp.include_router(cmd_handlers.build_router())
    # The agent picker exposes a callback_query handler — it MUST be
    # registered, but only on bots that can plausibly receive bare
    # commands in groups (group_require_mention=False). Registering on
    # all bots is harmless though — only the orchestrator's keyboard
    # actually gets buttons pressed.
    dp.include_router(agent_picker_handlers.build_router())
    dp.include_router(bot_management_handlers.build_router())
    dp.include_router(voice_handlers.build_router())
    dp.include_router(document_handlers.build_router())
    dp.include_router(photo_handlers.build_router())
    dp.include_router(text_handlers.build_router())
    dp.include_router(reaction_handlers.build_router())
    return dp


async def run_agent(
    name: str,
    cfg: AgentConfig,
    settings: Settings,
    session_store: SessionStore,
) -> None:
    token = cfg.resolve_token()
    bot = Bot(token=token, default=DefaultBotProperties(parse_mode="HTML"))

    # Build WARM first so HOT can push evicted-on-cap entries into it.
    warm = WarmMemory(Path(cfg.workspace))
    await warm.init()
    hot = HotMemory(
        Path(cfg.workspace),
        snippet_chars=cfg.hot_snippet_chars,
        max_bytes=cfg.hot_max_bytes,
        warm=warm,
    )
    await hot.init()
    active_tasks = ActiveTasks()
    chat_queue = PerChatQueue()

    me = await bot.get_me()

    # Register ourselves so sibling agents' AllowlistMiddleware can recognise
    # us as "one of our own bots" when handling @-mentions / replies. Without
    # this, `_addresses_other_bot` falls back to "no other known bots" and
    # never silences anyone — meaning two of our bots could both answer the
    # same message when only one is @-mentioned.
    bot_registry.register(me.username, me.id)

    # Also register in the inter-agent dispatch registry so siblings can call
    # us via the `dispatch_to_agent` MCP tool.
    await AgentRegistry.register(
        AgentHandle(
            name=name,
            bot=bot,
            cfg=cfg,
            settings=settings,
            chat_queue=chat_queue,
            hot=hot,
            session_store=session_store,
            active_tasks=active_tasks,
            bot_id=me.id,
            bot_username=me.username,
        )
    )

    # Per-agent allowlist overrides gateway-level if explicitly set (even []).
    # None means "inherit gateway-level allowlist".
    effective_user_ids = (
        cfg.allowlist_user_ids
        if cfg.allowlist_user_ids is not None
        else settings.gateway.allowlist_user_ids
    )
    effective_group_ids = (
        cfg.allowlist_group_ids
        if cfg.allowlist_group_ids is not None
        else settings.gateway.allowlist_group_ids
    )

    dp = _build_dispatcher(
        allowlist_user_ids=effective_user_ids,
        allowlist_group_ids=effective_group_ids,
        bot_username=me.username,
        bot_id=me.id,
        group_require_mention=cfg.group_require_mention,
        open_group_ids=cfg.open_group_ids,
    )
    log.info(
        "agent_starting",
        agent=name,
        bot_username=me.username,
        bot_id=me.id,
        workspace=cfg.workspace,
        allowlist_users=len(effective_user_ids),
        allowlist_groups=len(effective_group_ids),
        allowlist_scope="agent" if cfg.allowlist_user_ids is not None else "gateway",
        open_groups=len(cfg.open_group_ids),
    )

    # Resolve aiogram-known update types from registered handlers, then
    # ensure `managed_bot` is included — aiogram's auto-resolver doesn't
    # always pick up Update.managed_bot from F.managed_bot filters.
    allowed = list(dp.resolve_used_update_types())
    if "managed_bot" not in allowed:
        allowed.append("managed_bot")

    try:
        await dp.start_polling(
            bot,
            handle_signals=False,
            agent_name=name,
            agent_cfg=cfg,
            settings=settings,
            session_store=session_store,
            hot=hot,
            active_tasks=active_tasks,
            chat_queue=chat_queue,
            my_bot_id=me.id,
            allowed_updates=allowed,
        )
    except asyncio.CancelledError:
        log.info("agent_cancelled", agent=name)
        raise
    finally:
        bot_registry.unregister(me.username, me.id)
        await AgentRegistry.unregister(name)
        await chat_queue.close()
        await bot.session.close()
