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
        f"/tasks    — последние 10 задач этого агента (статусы)\n"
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
    """Show status for ALL registered agents in this chat.

    Earlier versions only reported the agent that received the command;
    now we iterate :class:`AgentRegistry` so the operator gets a single
    bird's-eye snapshot regardless of which bot they pinged.
    """
    from claude_agent.memory.cold import ColdMemory as _ColdMemory
    from claude_agent.memory.warm import WarmMemory as _WarmMemory
    from claude_agent.runner.agent_registry import AgentRegistry

    chat_id = message.chat.id
    names = AgentRegistry.names()
    if not names:
        await message.answer("Нет зарегистрированных агентов.")
        return

    lines: list[str] = [
        f"<b>chat:</b> <code>{chat_id}</code>",
        "",
    ]
    # Mark the responding agent so the operator sees who's actually
    # replying. Useful in multi-bot groups where any bot can answer /status.
    for idx, name in enumerate(names):
        handle = AgentRegistry.get(name)
        if handle is None:
            continue

        try:
            sid = await handle.session_store.get(name, chat_id)
        except Exception:  # noqa: BLE001
            sid = None
        try:
            stats = await handle.hot.stats()
        except Exception:  # noqa: BLE001
            stats = {"count": 0, "size_bytes": 0}
        try:
            warm_kb = (await _WarmMemory(handle.hot.workspace).size_bytes()) // 1024
        except Exception:  # noqa: BLE001
            warm_kb = 0
        try:
            cold_kb = (await _ColdMemory(handle.hot.workspace).size_bytes()) // 1024
        except Exception:  # noqa: BLE001
            cold_kb = 0
        try:
            active = await handle.active_tasks.is_active(name, chat_id)
        except Exception:  # noqa: BLE001
            active = False

        hot_kb = (stats.get("size_bytes", 0) or 0) // 1024
        sid_short = (sid[:8] + "…") if sid else "—"
        tag = " <i>← you</i>" if name == agent_name else ""

        if idx > 0:
            lines.append("")  # blank line between agents
        lines.append(f"<b>{name}</b> (@{handle.bot_username or '?'}){tag}")
        lines.append(f"session: <code>{sid_short}</code>")
        lines.append(f"active: {'⏳ yes' if active else 'no'}")
        lines.append(
            f"HOT: {stats.get('count', 0)} entries / {hot_kb} KB"
        )
        lines.append(f"WARM: {warm_kb} KB")
        lines.append(f"COLD: {cold_kb} KB")

    await message.answer("\n".join(lines), parse_mode="HTML")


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


async def handle_tasks(message: Message, agent_name: str) -> None:
    """Last 15 tasks across ALL agents, newest first.

    Each row carries the owning agent inline so you don't have to switch
    contexts. Active counts per agent are summarised on the first line.
    Direct read from TaskService — same data Mini App will get.
    """
    from claude_agent.runner.agent_registry import AgentRegistry
    from claude_agent.settings import PROJECT_ROOT
    from claude_agent.tasks.models import TaskStatus
    from claude_agent.tasks.service import TaskService
    from claude_agent.tasks.store import TaskStore

    db_path = PROJECT_ROOT / "data" / "gateway.db"
    if not db_path.exists():
        await message.reply("Task queue ещё не инициализирована.")
        return

    store = TaskStore(db_path)
    svc = TaskService(store)

    # Per-agent live counters first — gives at-a-glance load picture.
    names = AgentRegistry.names()
    header_bits: list[str] = []
    for name in names:
        pending = await svc.count(agent=name, status=TaskStatus.PENDING)
        in_progress = await svc.count(agent=name, status=TaskStatus.IN_PROGRESS)
        if pending or in_progress:
            header_bits.append(
                f"<b>{name}</b>: {in_progress}⟳ {pending}○"
            )

    # Global list, newest 15, no agent filter.
    rows = await svc.list(limit=15)
    if not rows and not header_bits:
        await message.answer("Задач пока нет.")
        return

    icon = {
        TaskStatus.PENDING: "○",
        TaskStatus.IN_PROGRESS: "⟳",
        TaskStatus.DONE: "✓",
        TaskStatus.FAILED: "✕",
        TaskStatus.CANCELLED: "⊘",
    }

    lines: list[str] = []
    if header_bits:
        lines.append(" · ".join(header_bits))
        lines.append("")
    lines.append(f"<b>Последние {len(rows)} задач:</b>")
    for t in rows:
        glyph = icon.get(t.status, "·")
        title = t.title[:50] + ("…" if len(t.title) > 50 else "")
        ts = t.created_at.strftime("%m-%d %H:%M")
        lines.append(
            f"<code>#{t.id:>3}</code> {glyph} {ts} "
            f"<i>{t.agent}</i>  {title}"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


def build_router() -> Router:
    router = Router(name="commands")
    router.message.register(handle_start, CommandStart())
    router.message.register(handle_help, Command("help"))
    router.message.register(handle_stop, Command("stop"))
    router.message.register(handle_status, Command("status"))
    router.message.register(handle_reset, Command("new"))
    router.message.register(handle_reset, Command("reset"))
    router.message.register(handle_compact, Command("compact"))
    router.message.register(handle_tasks, Command("tasks"))
    return router
