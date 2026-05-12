"""Document upload handler.

Telegram delivers files (.md, .zip, .py, .pdf, photos as documents, etc.) via
`message.document`. Without this handler aiogram has no subscriber and the
file is silently dropped. We download the file into the agent's
`<workspace>/inbox/` directory so the agent can Read / Bash with it directly.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from aiogram import F, Router
from aiogram.types import Message

from claude_agent.bot.processor import process_user_text
from claude_agent.bot.reactions import set_eyes
from claude_agent.logging_setup import get_logger
from claude_agent.memory.hot import HotMemory
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.chat_queue import PerChatQueue
from claude_agent.runner.sessions import SessionStore
from claude_agent.settings import AgentConfig, Settings

log = get_logger("bot.handlers.document")

_TG_FILE_LIMIT = 20 * 1024 * 1024  # 20MB — Telegram Bot API hard limit on download
_UNSAFE_FN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_filename(name: str | None) -> str:
    base = (name or "file").strip() or "file"
    base = _UNSAFE_FN.sub("_", base)
    if len(base) > 120:
        stem, _, ext = base.rpartition(".")
        base = (stem[:100] + "_" + uuid.uuid4().hex[:8] + ("." + ext if ext else ""))
    return base


async def handle_document(
    message: Message,
    agent_name: str,
    agent_cfg: AgentConfig,
    settings: Settings,
    session_store: SessionStore,
    hot: HotMemory,
    active_tasks: ActiveTasks,
    chat_queue: PerChatQueue,
    my_bot_id: int | None = None,
) -> None:
    if message.from_user is None or message.document is None:
        return

    document = message.document
    size = document.file_size or 0
    if size > _TG_FILE_LIMIT:
        await message.reply(
            f"Файл слишком большой ({size // (1024 * 1024)}MB) — "
            f"Telegram не отдаёт ботам файлы >20MB."
        )
        return

    inbox = Path(agent_cfg.workspace) / "data" / "inbox"
    try:
        inbox.mkdir(parents=True, exist_ok=True)
    except Exception as e:  # noqa: BLE001
        log.warning("inbox_mkdir_failed", error=str(e), workspace=agent_cfg.workspace)
        await message.reply(f"Не удалось создать inbox: {e}")
        return

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target = inbox / f"{timestamp}_{_safe_filename(document.file_name)}"

    try:
        file = await message.bot.get_file(document.file_id)
        if file.file_path is None:
            await message.reply("Telegram вернул файл без file_path — повтори отправку.")
            return
        await message.bot.download_file(file.file_path, destination=target)
    except Exception as e:  # noqa: BLE001
        log.exception("document_download_failed", error=str(e))
        await message.reply(f"Не удалось скачать файл: {type(e).__name__}: {e}")
        return

    log.info(
        "document_received",
        agent=agent_name,
        chat_id=message.chat.id,
        path=str(target),
        name=document.file_name,
        mime=document.mime_type,
        size=size,
    )

    await set_eyes(message.bot, message.chat.id, message.message_id)

    caption = (message.caption or "").strip()
    if not caption:
        caption = f"Получил файл «{document.file_name}». Обработай как считаешь нужным."

    attachments = [
        {
            "path": str(target),
            "name": document.file_name,
            "mime": document.mime_type,
            "size_bytes": size,
        }
    ]

    async def work() -> None:
        await process_user_text(
            message,
            caption,
            agent_name=agent_name,
            agent_cfg=agent_cfg,
            settings=settings,
            session_store=session_store,
            hot=hot,
            active_tasks=active_tasks,
            source_tag="external_media",
            my_bot_id=my_bot_id,
            attachments=attachments,
        )

    await chat_queue.enqueue(message.chat.id, work)


def build_router() -> Router:
    router = Router(name="document")
    router.message.register(handle_document, F.document)
    return router
