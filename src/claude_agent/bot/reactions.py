"""Set/handle Telegram message reactions."""
from __future__ import annotations

from aiogram import Bot
from aiogram.types import ReactionTypeEmoji

from claude_agent.logging_setup import get_logger

log = get_logger("bot.reactions")

EYES = "👀"


async def set_eyes(bot: Bot, chat_id: int, message_id: int) -> None:
    """Acknowledge receipt with an eyes emoji reaction. Best-effort."""
    try:
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji=EYES)],
            is_big=False,
        )
    except Exception as e:  # noqa: BLE001
        log.debug("reaction_failed", error=str(e), chat_id=chat_id)
