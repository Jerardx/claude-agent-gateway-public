from __future__ import annotations

import html
import uuid
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.types import Message

from claude_agent.bot.processor import process_user_text
from claude_agent.bot.reactions import set_eyes
from claude_agent.logging_setup import get_logger
from claude_agent.memory.hot import HotMemory
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.chat_queue import PerChatQueue
from claude_agent.runner.sessions import SessionStore
from claude_agent.settings import AgentConfig, Settings
from claude_agent.stt.elevenlabs import transcribe

log = get_logger("bot.handlers.voice")


async def _download(bot: Bot, file_id: str, target: Path) -> bool:
    try:
        file = await bot.get_file(file_id)
        if file.file_path is None:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        await bot.download_file(file.file_path, destination=target)
        return target.exists() and target.stat().st_size > 0
    except Exception as e:  # noqa: BLE001
        log.exception("voice_download_failed", error=str(e))
        return False


async def handle_voice(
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
    if message.from_user is None:
        return

    media = message.voice or message.audio
    if media is None:
        return

    media_dir = Path(settings.agents_config).parent.parent / "data" / "media"
    target = media_dir / f"{uuid.uuid4().hex}_{media.file_unique_id}.ogg"

    if not await _download(message.bot, media.file_id, target):
        await message.reply("Не удалось скачать голосовое.")
        return

    if not settings.elevenlabs_api_key:
        await message.reply("ElevenLabs API key не настроен — транскрипция недоступна.")
        return

    result = await transcribe(target, settings.elevenlabs_api_key)
    try:
        target.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass

    if result is None:
        await message.reply("Не удалось распознать голосовое.")
        return

    transcript, lang = result
    if agent_cfg.voice_show_transcript:
        lang_label = f" ({lang})" if lang else ""
        try:
            await message.reply(
                f"<i>🎤{lang_label}: {html.escape(transcript)}</i>",
                parse_mode="HTML",
            )
        except Exception:  # noqa: BLE001
            pass

    await set_eyes(message.bot, message.chat.id, message.message_id)

    async def work() -> None:
        await process_user_text(
            message,
            transcript,
            agent_name=agent_name,
            agent_cfg=agent_cfg,
            settings=settings,
            session_store=session_store,
            hot=hot,
            active_tasks=active_tasks,
            source_tag="own_voice",
            my_bot_id=my_bot_id,
        )

    await chat_queue.enqueue(message.chat.id, work)


def build_router() -> Router:
    router = Router(name="voice")
    router.message.register(handle_voice, F.voice | F.audio)
    return router
