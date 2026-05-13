"""Send long Claude responses to Telegram with HTML→plaintext fallback,
plus auto-send of files written by the agent in the same turn.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, Message

from claude_agent.bot.render import chunk, render_telegram_html
from claude_agent.logging_setup import get_logger

log = get_logger("bot.sender")

_ALLOWED_DOCUMENT_EXTS = frozenset({
    ".md", ".txt", ".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml",
    ".csv", ".tsv", ".log", ".sql",
    ".pdf", ".html", ".htm", ".epub",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp",
    ".docx", ".xlsx", ".pptx", ".odt",
    ".zip", ".tar", ".gz", ".7z",
    ".mp3", ".wav", ".ogg", ".m4a",
    ".mp4", ".webm",
})
_MAX_TG_SEND_BYTES = 50 * 1024 * 1024  # bot upload limit

# Matches git-bash style paths: /d/Projects/... → D:\Projects\...
_GITBASH_PATH_RE = re.compile(r"^/([a-zA-Z])(/.*)?$")


def _normalize_path(raw: str) -> str:
    """Convert git-bash style paths to native Windows paths.

    Claude Code CLI running under git-bash reports paths like
    ``/d/Projects/ClaudeAgent/tmp/file.md``.  Python's ``Path.resolve()``
    on Windows treats ``/d/`` as the root of the current drive, producing
    ``C:\\d\\Projects\\...`` instead of ``D:\\Projects\\...``, which then
    fails the workspace membership check.

    Converts ``/x/<rest>`` → ``X:\\<rest>`` before handing off to Path.
    On non-Windows platforms the string is returned unchanged.
    """
    if sys.platform != "win32":
        return raw
    m = _GITBASH_PATH_RE.match(raw)
    if m:
        drive = m.group(1).upper()
        rest = (m.group(2) or "").replace("/", "\\").lstrip("\\")
        return f"{drive}:\\{rest}"
    return raw


def _is_safe_to_send(raw_path: str, workspace: Path) -> Path | None:
    """Resolve, validate, and return a Path if it's safe to upload."""
    try:
        p = Path(_normalize_path(raw_path)).expanduser().resolve()
    except Exception:  # noqa: BLE001
        return None

    try:
        p.relative_to(workspace.resolve())
    except ValueError:
        log.debug("send_skip_outside_workspace", path=str(p), workspace=str(workspace))
        return None

    if not p.exists() or not p.is_file():
        log.debug("send_skip_missing", path=str(p))
        return None

    if p.suffix.lower() not in _ALLOWED_DOCUMENT_EXTS:
        log.debug("send_skip_ext", path=str(p), suffix=p.suffix)
        return None

    try:
        size = p.stat().st_size
    except Exception:  # noqa: BLE001
        return None

    if size == 0:
        log.debug("send_skip_empty", path=str(p))
        return None
    if size > _MAX_TG_SEND_BYTES:
        log.warning("send_skip_too_large", path=str(p), size=size)
        return None

    return p


async def send_written_files(
    bot: Bot,
    chat_id: int,
    raw_paths: list[str],
    workspace: Path,
    reply_to_message_id: int | None = None,
) -> int:
    """Send files that Claude's `Write` tool produced during this turn.

    Filters: must reside within `workspace`, allowed extension, ≤50MB, exists,
    non-empty. Duplicates are deduped. Returns the number actually uploaded.
    """
    seen: set[str] = set()
    sent = 0
    for raw in raw_paths:
        if raw in seen:
            continue
        seen.add(raw)

        path = _is_safe_to_send(raw, workspace)
        if path is None:
            continue

        try:
            await bot.send_document(
                chat_id=chat_id,
                document=FSInputFile(path, filename=path.name),
                reply_to_message_id=reply_to_message_id,
                disable_notification=True,
            )
            sent += 1
            log.info("file_sent", path=str(path))
        except Exception as e:  # noqa: BLE001
            log.warning("send_document_failed", path=str(path), error=str(e))
    return sent


async def send_response_to_chat(
    bot: Bot,
    *,
    chat_id: int,
    text: str,
    reply_to_message_id: int | None = None,
    thread_id: int | None = None,
) -> None:
    """Send `text` to a chat, chunked, with HTML render and plaintext fallback.

    Used both by user-facing replies (``send_response``) and by inter-agent
    dispatch (no aiogram ``Message`` to reply to). ``reply_to_message_id`` is
    applied only to the FIRST chunk.
    """
    if not text.strip():
        text = "[empty response]"

    chunks = chunk(text)
    for i, raw in enumerate(chunks):
        rendered = render_telegram_html(raw)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=rendered,
                parse_mode="HTML",
                reply_to_message_id=reply_to_message_id if i == 0 else None,
                message_thread_id=thread_id,
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as e:
            log.warning("html_parse_failed_falling_back", error=str(e), chunk_index=i)
            await bot.send_message(
                chat_id=chat_id,
                text=raw,
                reply_to_message_id=reply_to_message_id if i == 0 else None,
                message_thread_id=thread_id,
                disable_web_page_preview=True,
            )


async def send_response(bot: Bot, original: Message, text: str) -> None:
    """Send `text` as a reply to `original`, chunked, with HTML / plaintext fallback."""
    await send_response_to_chat(
        bot,
        chat_id=original.chat.id,
        text=text,
        reply_to_message_id=original.message_id,
        thread_id=getattr(original, "message_thread_id", None),
    )
