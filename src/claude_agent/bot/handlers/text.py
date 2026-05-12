from __future__ import annotations

from aiogram import F, Router
from aiogram.types import Message

from claude_agent.bot.processor import process_user_text
from claude_agent.bot.reactions import set_eyes
from claude_agent.memory.hot import HotMemory
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.chat_queue import PerChatQueue
from claude_agent.runner.sessions import SessionStore
from claude_agent.settings import AgentConfig, Settings

async def handle_text(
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
    if message.from_user is None or message.text is None:
        return

    await set_eyes(message.bot, message.chat.id, message.message_id)

    text = message.text

    async def work() -> None:
        await process_user_text(
            message,
            text,
            agent_name=agent_name,
            agent_cfg=agent_cfg,
            settings=settings,
            session_store=session_store,
            hot=hot,
            active_tasks=active_tasks,
            my_bot_id=my_bot_id,
        )

    await chat_queue.enqueue(message.chat.id, work)


def build_router() -> Router:
    router = Router(name="text")
    router.message.register(handle_text, F.text & ~F.text.startswith("/"))
    return router
