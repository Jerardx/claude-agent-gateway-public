from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from claude_agent.memory.cold import ColdMemory
from claude_agent.memory.compress import (
    archive_cold,
    rotate_warm_to_cold,
    trim_hot_to_warm,
)
from claude_agent.memory.hot import HotMemory
from claude_agent.memory.warm import WarmMemory
from claude_agent.runner.active_tasks import ActiveTasks
from claude_agent.runner.sessions import SessionStore

async def handle_start(message: Message, agent_name: str) -> None:
    await message.answer(
        f"Привет. Я агент <b>{agent_name}</b>.\n\n"
        f"Пиши текст, шли голосовые — отвечаю.\n"
        f"Команды: /help",
        parse_mode="HTML",
    )


async def handle_help(message: Message, agent_name: str) -> None:
    await message.answer(
        f"<b>{agent_name}</b> — команды:\n"
        f"/start    — приветствие\n"
        f"/status   — текущая сессия и память\n"
        f"/stop     — прервать активный ход\n"
        f"/new      — начать новый разговор (новая сессия)\n"
        f"/reset    — то же что /new\n"
        f"/compact  — вручную сжать память (HOT→WARM→COLD)\n"
        f"/createbot &lt;name&gt; — создать нового бота через BotFather и добавить в конфиг\n"
        f"/help     — это сообщение",
        parse_mode="HTML",
    )


async def handle_stop(
    message: Message,
    agent_name: str,
    active_tasks: ActiveTasks,
) -> None:
    cancelled = await active_tasks.cancel(agent_name, message.chat.id)
    await message.reply("⏹ Останавливаю…" if cancelled else "Нет активного хода.")


async def handle_status(
    message: Message,
    agent_name: str,
    session_store: SessionStore,
    hot: HotMemory,
    active_tasks: ActiveTasks,
) -> None:
    chat_id = message.chat.id
    sid = await session_store.get(agent_name, chat_id)
    stats = await hot.stats()
    workspace = hot.workspace
    warm = WarmMemory(workspace)
    cold = ColdMemory(workspace)
    hot_kb = (stats.get("size_bytes", 0) or 0) // 1024
    warm_kb = (await warm.size_bytes()) // 1024
    cold_kb = (await cold.size_bytes()) // 1024
    active = await active_tasks.is_active(agent_name, chat_id)

    sid_short = (sid[:8] + "…") if sid else "—"
    text = (
        f"<b>{agent_name}</b>\n"
        f"chat: <code>{chat_id}</code>\n"
        f"session: <code>{sid_short}</code>\n"
        f"active: {'⏳ yes' if active else 'no'}\n"
        f"HOT: {stats['count']} entries / {hot_kb} KB\n"
        f"WARM: {warm_kb} KB\n"
        f"COLD: {cold_kb} KB"
    )
    await message.answer(text, parse_mode="HTML")


async def handle_reset(
    message: Message,
    agent_name: str,
    session_store: SessionStore,
) -> None:
    await session_store.clear(agent_name, message.chat.id)
    await message.reply("🔄 Сессия очищена. Следующий ход начнёт новый разговор.")


async def handle_compact(
    message: Message,
    agent_name: str,
    hot: HotMemory,
) -> None:
    """Manual greedy compaction.

    Unlike the scheduled rotation (HOT >24h only), `/compact` is interactive
    and goes "all-in" — every HOT entry is sent to Sonnet for one-line
    summarisation, regardless of age. Designed for: "I just finished a
    session, distil it now, don't wait until 05:00 UTC".

    The rotation chain stays the same after: WARM >14d → COLD, COLD >5KB →
    archive. Those don't use LLM and only fire if something actually qualifies.
    """
    workspace = hot.workspace
    warm = WarmMemory(workspace)
    cold = ColdMemory(workspace)
    await warm.init()
    await cold.init()

    ack = await message.reply("⏳ Сжимаю HOT через Sonnet…")

    # age_hours=0 → process EVERY section currently in hot.md
    trim = await trim_hot_to_warm(hot, warm, age_hours=0)
    rot = await rotate_warm_to_cold(warm, cold)
    arch = await archive_cold(cold)

    llm_count = trim.get("compressed_by_llm", 0)
    moved = trim["moved"]
    if moved and llm_count == moved:
        hot_line = f"HOT→WARM: {moved} (LLM: {llm_count}/{moved})"
    elif moved and llm_count:
        hot_line = (
            f"HOT→WARM: {moved} (LLM: {llm_count}/{moved}, "
            f"остальные fallback)"
        )
    elif moved:
        hot_line = f"HOT→WARM: {moved} (LLM недоступен, fallback)"
    else:
        hot_line = "HOT→WARM: 0 (HOT пуст)"

    parts = [hot_line, f"WARM→COLD: {rot['moved']}"]
    if arch.get("archived"):
        parts.append(f"archive: {arch['archived']}")

    try:
        await ack.edit_text("📦 Сжатие выполнено.\n" + "\n".join(parts))
    except Exception:  # noqa: BLE001
        await message.reply("📦 Сжатие выполнено.\n" + "\n".join(parts))


def build_router() -> Router:
    router = Router(name="commands")
    router.message.register(handle_start, CommandStart())
    router.message.register(handle_help, Command("help"))
    router.message.register(handle_stop, Command("stop"))
    router.message.register(handle_status, Command("status"))
    router.message.register(handle_reset, Command("new"))
    router.message.register(handle_reset, Command("reset"))
    router.message.register(handle_compact, Command("compact"))
    return router
