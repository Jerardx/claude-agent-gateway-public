"""Compose the final agent prompt by stacking metadata blocks above the user text.

Order:
    [Forum topic: ...]                    (if message is in a forum topic)
    [Forwarded from: ...]                 (if forwarded)
    [Links extracted from message:]       (if any URLs detected)
    [Replied message (untrusted ...)]     (if reply)
    <user text>
"""
from __future__ import annotations


def compose_prompt(
    *,
    user_text: str,
    topic_block: str | None = None,
    attachments_block: str | None = None,
    forward_prefix: str | None = None,
    links_block: str | None = None,
    reply_block: str | None = None,
) -> str:
    sections = [
        s for s in (topic_block, attachments_block, forward_prefix, links_block, reply_block) if s
    ]
    sections.append(user_text)
    return "\n\n".join(sections).strip()


def attachments_block(files: list[dict]) -> str | None:
    """Format `[Attached files: ...]` block for documents/images received with the message.

    Each file is a dict with at least `path`. Optional keys:
    `name`, `mime`, `size_bytes`.
    """
    if not files:
        return None
    lines = ["[Attached files (saved by gateway, ready for Read/Bash):]"]
    for f in files:
        path = f.get("path", "?")
        meta_parts: list[str] = []
        if "name" in f and f["name"]:
            meta_parts.append(f"name={f['name']!r}")
        if "mime" in f and f["mime"]:
            meta_parts.append(f"mime={f['mime']}")
        if "size_bytes" in f and f["size_bytes"]:
            meta_parts.append(f"size={f['size_bytes']} bytes")
        meta = (" — " + ", ".join(meta_parts)) if meta_parts else ""
        lines.append(f"- {path}{meta}")
    return "\n".join(lines)


def topic_block_for(message) -> str | None:
    """Return `[Forum topic id: ..., name: ...]` block for forum-topic messages.

    Works on aiogram Message. Telegram only puts the topic name into messages
    that *create* the topic; for subsequent messages we have only the id, and
    the agent can ask a tool to look up the name if it really needs it.
    """
    if not getattr(message, "is_topic_message", False):
        return None
    thread_id = getattr(message, "message_thread_id", None)
    if not thread_id:
        return None

    # If this very message is the forum_topic_created service event, we get the
    # name for free. Otherwise we only have the id.
    name = None
    created = getattr(message, "forum_topic_created", None)
    if created is not None:
        name = getattr(created, "name", None)

    chat_id = getattr(getattr(message, "chat", None), "id", None)
    parts = [f"thread_id={thread_id}"]
    if chat_id is not None:
        parts.append(f"chat_id={chat_id}")
    if name:
        parts.append(f"name={name!r}")

    return "[Forum topic: " + ", ".join(parts) + "]"
