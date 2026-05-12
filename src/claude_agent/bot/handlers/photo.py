"""Photo upload handler.

Telegram delivers compressed images via `message.photo` (a list of
PhotoSize thumbnails — the last one is the highest-resolution original).
Without this handler aiogram has no subscriber and the photo is silently
dropped. We download the largest size into the agent's
`<workspace>/data/inbox/` directory so the agent can Read it directly
(Claude is multimodal and reads images natively).

Media groups (albums) are buffered: when the user sends multiple photos
at once, Telegram delivers them as separate messages sharing the same
`media_group_id`. We collect them for a short debounce window and then
process the whole album as a single turn so the agent sees all photos
together.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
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

log = get_logger("bot.handlers.photo")

_TG_FILE_LIMIT = 20 * 1024 * 1024  # 20MB — Telegram Bot API hard limit on download
_ALBUM_DEBOUNCE_SEC = 1.5  # wait for trailing photos of the same media group


@dataclass
class _AlbumBuffer:
    """Per-media_group_id state held while we collect trailing messages."""

    messages: list[Message] = field(default_factory=list)
    flush_task: asyncio.Task | None = None
    deps: dict | None = None  # captured from first arrival, used by flush


_albums: dict[str, _AlbumBuffer] = {}
_albums_lock = asyncio.Lock()


async def handle_photo(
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
    if message.from_user is None or not message.photo:
        return

    deps = dict(
        agent_name=agent_name,
        agent_cfg=agent_cfg,
        settings=settings,
        session_store=session_store,
        hot=hot,
        active_tasks=active_tasks,
        chat_queue=chat_queue,
        my_bot_id=my_bot_id,
    )

    group_id = message.media_group_id
    if group_id:
        await _enqueue_album_message(group_id, message, deps)
        return

    # Single-photo path.
    await set_eyes(message.bot, message.chat.id, message.message_id)
    await _process_album([message], deps)


async def _enqueue_album_message(
    group_id: str, message: Message, deps: dict
) -> None:
    async with _albums_lock:
        buf = _albums.get(group_id)
        if buf is None:
            buf = _AlbumBuffer(deps=deps)
            _albums[group_id] = buf
        buf.messages.append(message)
        is_first = len(buf.messages) == 1
        if buf.flush_task is not None:
            buf.flush_task.cancel()
        buf.flush_task = asyncio.create_task(
            _flush_after_delay(group_id),
            name=f"album-flush-{group_id}",
        )

    # Ack only the first arrival — extra reactions on each photo would be noisy.
    if is_first:
        try:
            await set_eyes(message.bot, message.chat.id, message.message_id)
        except Exception as e:  # noqa: BLE001
            log.debug("set_eyes_failed", error=str(e))


async def _flush_after_delay(group_id: str) -> None:
    try:
        await asyncio.sleep(_ALBUM_DEBOUNCE_SEC)
    except asyncio.CancelledError:
        return

    async with _albums_lock:
        buf = _albums.pop(group_id, None)
    if buf is None or not buf.messages or buf.deps is None:
        return

    log.info("album_flush", group_id=group_id, count=len(buf.messages))
    try:
        await _process_album(buf.messages, buf.deps)
    except Exception as e:  # noqa: BLE001
        log.exception("album_process_failed", error=str(e), group_id=group_id)


async def _process_album(messages: list[Message], deps: dict) -> None:
    """Download every photo in the batch and dispatch a single turn."""
    if not messages:
        return

    head = messages[0]
    agent_cfg: AgentConfig = deps["agent_cfg"]

    inbox = Path(agent_cfg.workspace) / "data" / "inbox"
    try:
        inbox.mkdir(parents=True, exist_ok=True)
    except Exception as e:  # noqa: BLE001
        log.warning("inbox_mkdir_failed", error=str(e), workspace=agent_cfg.workspace)
        try:
            await head.reply(f"Не удалось создать inbox: {e}")
        except Exception:  # noqa: BLE001
            pass
        return

    attachments: list[dict] = []
    captions: list[str] = []
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    for idx, msg in enumerate(messages, start=1):
        if not msg.photo:
            continue
        photo = msg.photo[-1]  # largest available
        size = photo.file_size or 0
        if size > _TG_FILE_LIMIT:
            log.warning("photo_too_large", size=size, group=msg.media_group_id)
            continue

        filename = (
            f"{timestamp}_{idx:02d}_{photo.file_unique_id}_{uuid.uuid4().hex[:6]}.jpg"
        )
        target = inbox / filename
        try:
            file = await msg.bot.get_file(photo.file_id)
            if file.file_path is None:
                log.warning("photo_no_file_path", group=msg.media_group_id)
                continue
            await msg.bot.download_file(file.file_path, destination=target)
        except Exception as e:  # noqa: BLE001
            log.exception("photo_download_failed", error=str(e))
            continue

        attachments.append(
            {
                "path": str(target),
                "name": filename,
                "mime": "image/jpeg",
                "size_bytes": size,
            }
        )

        cap = (msg.caption or "").strip()
        if cap:
            captions.append(cap)

    if not attachments:
        try:
            await head.reply("Не удалось скачать ни одно изображение из сообщения.")
        except Exception:  # noqa: BLE001
            pass
        return

    log.info(
        "photo_received",
        agent=deps["agent_name"],
        chat_id=head.chat.id,
        count=len(attachments),
        media_group_id=head.media_group_id,
    )

    # Telegram puts the caption only on one photo of an album (usually the
    # first), but if the user typed nothing — fall back to a default.
    text = " ".join(captions).strip()
    if not text:
        if len(attachments) == 1:
            text = "Получил изображение. Посмотри что на нём и обработай как считаешь нужным."
        else:
            text = (
                f"Получил {len(attachments)} изображений (альбом). "
                f"Посмотри что на них и обработай как считаешь нужным."
            )

    chat_queue: PerChatQueue = deps["chat_queue"]

    async def work() -> None:
        await process_user_text(
            head,
            text,
            agent_name=deps["agent_name"],
            agent_cfg=agent_cfg,
            settings=deps["settings"],
            session_store=deps["session_store"],
            hot=deps["hot"],
            active_tasks=deps["active_tasks"],
            source_tag="external_media",
            my_bot_id=deps["my_bot_id"],
            attachments=attachments,
        )

    await chat_queue.enqueue(head.chat.id, work)


def build_router() -> Router:
    router = Router(name="photo")
    router.message.register(handle_photo, F.photo)
    return router
