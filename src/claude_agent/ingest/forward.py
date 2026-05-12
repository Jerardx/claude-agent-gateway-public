"""Build forward-source prefix for forwarded Telegram messages.

Telegram exposes forward_origin as one of:
    MessageOriginUser        — sender_user (regular user)
    MessageOriginHiddenUser  — sender_user_name (hidden user)
    MessageOriginChat        — sender_chat (anonymous group sender)
    MessageOriginChannel     — chat (channel post)
"""
from __future__ import annotations


def _extract_sender_name(origin) -> str:
    if origin is None:
        return "unknown"

    sender_user = getattr(origin, "sender_user", None)
    if sender_user is not None:
        full_name = getattr(sender_user, "full_name", None)
        if full_name:
            return full_name
        first = getattr(sender_user, "first_name", "") or ""
        last = getattr(sender_user, "last_name", "") or ""
        joined = f"{first} {last}".strip()
        if joined:
            return joined
        username = getattr(sender_user, "username", None)
        if username:
            return f"@{username}"

    hidden = getattr(origin, "sender_user_name", None)
    if hidden:
        return hidden

    sender_chat = getattr(origin, "sender_chat", None)
    if sender_chat is not None:
        title = getattr(sender_chat, "title", None)
        if title:
            return title

    channel = getattr(origin, "chat", None)
    if channel is not None:
        title = getattr(channel, "title", None)
        if title:
            return title

    return "unknown"


def forward_prefix(forward_origin) -> str | None:
    """Return `[Forwarded from: <Name>]` or None when message is not forwarded."""
    if forward_origin is None:
        return None
    return f"[Forwarded from: {_extract_sender_name(forward_origin)}]"
