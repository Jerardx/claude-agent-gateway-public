"""Handle inbound reactions from users (someone reacted to a message).

Phase 3: log only. Future phases may surface reactions to the agent as feedback.
"""
from __future__ import annotations

from aiogram import Router
from aiogram.types import MessageReactionUpdated

from claude_agent.logging_setup import get_logger

log = get_logger("bot.handlers.reactions")


async def handle_reaction_update(event: MessageReactionUpdated, agent_name: str) -> None:
    user_id = event.user.id if event.user else None
    new_emoji = [
        getattr(r, "emoji", None) for r in (event.new_reaction or [])
        if getattr(r, "type", None) == "emoji"
    ]
    log.info(
        "user_reaction",
        agent=agent_name,
        chat_id=event.chat.id,
        message_id=event.message_id,
        user_id=user_id,
        new=new_emoji,
    )


def build_router() -> Router:
    router = Router(name="reactions")
    router.message_reaction.register(handle_reaction_update)
    return router
