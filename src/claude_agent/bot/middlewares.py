from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from claude_agent.bot import bot_registry
from claude_agent.logging_setup import get_logger

log = get_logger("bot.middleware")


def _is_addressed_to_bot(msg: Message, bot_username: str | None, bot_id: int | None) -> bool:
    """Return True if the message addresses our bot in a group chat.

    Address criteria (any of):
        - reply_to_message is from our bot
        - message text/caption contains @bot_username
        - text/caption mentions the bot via text_mention entity
    """
    reply = msg.reply_to_message
    if reply is not None and reply.from_user is not None and reply.from_user.id == bot_id:
        return True

    text = msg.text or msg.caption or ""
    if bot_username and f"@{bot_username}".lower() in text.lower():
        return True

    for ent in (msg.entities or []) + (msg.caption_entities or []):
        if getattr(ent, "type", None) == "text_mention":
            mentioned = getattr(ent, "user", None)
            if mentioned is not None and getattr(mentioned, "id", None) == bot_id:
                return True
    return False


def _addresses_other_bot(msg: Message, bot_username: str | None, bot_id: int | None) -> bool:
    """Return True if the message clearly addresses a DIFFERENT bot of OURS.

    Used so an agent that normally answers all messages (group_require_mention=False)
    stays silent when the user explicitly addresses a sibling bot in the same
    group — letting that sibling reply without two of our bots doubling up.

    Important: we only count a message as "addressing another bot" when the
    referenced bot is one of OUR own bots (registered in `bot_registry` at
    startup). A random `@some_bot` mention or a quoted log line containing
    `@unrelated_bot` does NOT silence us — otherwise we'd be muted by any
    text that happens to mention any bot username anywhere on Telegram.

    Detection sources (all gated by bot_registry membership):
        - reply_to_message is from one of OUR other bots
        - text_mention entity points to one of OUR other bots
        - `mention` entity (@username) where the username is one of OUR other bots
    """
    text = msg.text or msg.caption or ""

    # Reply to one of our other bots
    reply = msg.reply_to_message
    if reply is not None and reply.from_user is not None:
        ru = reply.from_user
        ru_id = getattr(ru, "id", None)
        if (
            getattr(ru, "is_bot", False)
            and ru_id != bot_id
            and bot_registry.has_bot_id(ru_id)
        ):
            return True

    own = (bot_username or "").lower()
    for ent in (msg.entities or []) + (msg.caption_entities or []):
        etype = getattr(ent, "type", None)
        if etype == "text_mention":
            mu = getattr(ent, "user", None)
            mu_id = getattr(mu, "id", None) if mu is not None else None
            if (
                mu is not None
                and getattr(mu, "is_bot", False)
                and mu_id != bot_id
                and bot_registry.has_bot_id(mu_id)
            ):
                return True
        elif etype == "mention":
            # @username — extract from text by entity offset/length
            offset = getattr(ent, "offset", None)
            length = getattr(ent, "length", None)
            if offset is None or length is None:
                continue
            mention = text[offset : offset + length].lstrip("@").lower()
            if not mention or mention == own:
                continue
            if bot_registry.has_username(mention):
                return True
    return False


class AllowlistMiddleware(BaseMiddleware):
    """Two-tier filter with optional "open" groups:
        - private chat (DM):  user_id must be in allowlist_user_ids
        - group / supergroup:
            * chat_id must be in allowlist_group_ids
            * if chat_id is in `open_group_ids`:
                - user_id-allowlist is SKIPPED (anyone in this chat can use it)
                - @-mention is FORCED required (regardless of
                  group_require_mention) — prevents bot from spamming every
                  message in a public group
            * otherwise:
                - user_id must be in allowlist_user_ids
                - if group_require_mention=True → mention required
        - channel posts:      always rejected
    """

    def __init__(
        self,
        allowed_user_ids: list[int],
        allowed_group_ids: list[int],
        bot_username: str | None,
        bot_id: int | None,
        group_require_mention: bool = True,
        open_group_ids: list[int] | None = None,
    ) -> None:
        self.allowed_users = set(allowed_user_ids)
        self.allowed_groups = set(allowed_group_ids)
        self.bot_username = bot_username
        self.bot_id = bot_id
        self.group_require_mention = group_require_mention
        self.open_groups = set(open_group_ids or [])

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        # Inline-keyboard picks come in as CallbackQuery, not Message. A
        # non-allowlisted group member who can SEE the agent-picker buttons
        # would otherwise be free to /stop everyone's tasks — block here.
        if isinstance(event, CallbackQuery):
            return await self._check_callback(handler, event, data)
        if not isinstance(event, Message):
            return await handler(event, data)

        chat_type = event.chat.type
        user = event.from_user

        if chat_type in ("group", "supergroup"):
            if event.chat.id not in self.allowed_groups:
                log.info("dropped_group_not_allowed", chat_id=event.chat.id)
                return None

            is_open_group = event.chat.id in self.open_groups

            # In closed groups the user must be allowlisted. In open groups
            # this check is skipped — anyone in the chat can use the bot.
            if not is_open_group:
                if user is None or user.id not in self.allowed_users:
                    log.info(
                        "dropped_group_user_not_allowed",
                        chat_id=event.chat.id,
                        user_id=user.id if user else None,
                    )
                    return None

            addresses_us = _is_addressed_to_bot(event, self.bot_username, self.bot_id)
            addresses_other = _addresses_other_bot(event, self.bot_username, self.bot_id)

            # Priority: if our bot is explicitly addressed, always respond.
            # Otherwise, if a DIFFERENT bot is addressed — stay silent (so the
            # other bot can answer without us doubling up).
            # If nobody specific is addressed:
            #   - open group: ALWAYS require mention (forced, regardless of
            #     group_require_mention) — prevents spam in a public chat
            #   - closed group: respect group_require_mention as configured
            if addresses_us:
                return await handler(event, data)
            reply = event.reply_to_message
            reply_from_bot_id = (
                reply.from_user.id
                if reply is not None and reply.from_user is not None and getattr(reply.from_user, "is_bot", False)
                else None
            )
            text_preview = (event.text or event.caption or "")[:80]
            if addresses_other:
                log.info(
                    "dropped_group_other_bot_addressed",
                    chat_id=event.chat.id,
                    thread_id=getattr(event, "message_thread_id", None),
                    reply_from_bot_id=reply_from_bot_id,
                    our_bot_id=self.bot_id,
                    text_preview=text_preview,
                )
                return None
            if is_open_group:
                log.info(
                    "dropped_open_group_no_mention",
                    chat_id=event.chat.id,
                    user_id=user.id if user else None,
                    text_preview=text_preview,
                )
                return None
            if self.group_require_mention:
                log.info(
                    "dropped_group_not_addressed",
                    chat_id=event.chat.id,
                    thread_id=getattr(event, "message_thread_id", None),
                    text_preview=text_preview,
                )
                return None
            return await handler(event, data)

        if chat_type == "private":
            if user is None or user.id not in self.allowed_users:
                log.info("dropped_dm_user_not_allowed", user_id=user.id if user else None)
                return None
            return await handler(event, data)

        # channel posts and unknown chat types
        log.info("dropped_unsupported_chat_type", chat_type=chat_type)
        return None

    async def _check_callback(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: CallbackQuery,
        data: dict[str, Any],
    ) -> Any:
        """Apply the same chat/user allowlist to inline-button presses.

        Mirrors the Message branch's rules but uses ``event.message.chat``
        (the message that carries the buttons) and ``event.from_user``
        (whoever pressed the button). Open-group rules don't apply —
        callbacks are inherently a follow-up to a message we already sent,
        so the public-spam concern doesn't exist here.
        """
        msg = event.message
        user = event.from_user
        if msg is None or user is None:
            log.info("dropped_callback_missing_chat_or_user")
            return None

        chat_type = msg.chat.type
        if chat_type in ("group", "supergroup"):
            if msg.chat.id not in self.allowed_groups:
                log.info(
                    "dropped_callback_group_not_allowed",
                    chat_id=msg.chat.id,
                )
                return None
            # Open groups: skip per-user allowlist (matches Message-side
            # behaviour where the public-chat is effectively a single
            # trust zone).
            if msg.chat.id in self.open_groups:
                return await handler(event, data)
            if user.id not in self.allowed_users:
                log.info(
                    "dropped_callback_user_not_allowed",
                    chat_id=msg.chat.id,
                    user_id=user.id,
                )
                return None
            return await handler(event, data)

        if chat_type == "private":
            if user.id not in self.allowed_users:
                log.info("dropped_callback_dm_user_not_allowed", user_id=user.id)
                return None
            return await handler(event, data)

        log.info("dropped_callback_unsupported_chat_type", chat_type=chat_type)
        return None
