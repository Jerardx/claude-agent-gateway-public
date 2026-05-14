from __future__ import annotations

import asyncio
import html as _html

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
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
    # Каждая команда работает и на английском, и на русском — варианты
    # перечислены через "·". Регистр не имеет значения (/Стоп = /стоп).
    await message.answer(
        f"<b>{agent_name}</b> — команды:\n"
        f"/start — приветствие\n"
        f"/help · /помощь — это сообщение\n"
        f"/status · /статус — состояние сессии и память\n"
        f"/stop · /стоп — прервать активный ход\n"
        f"/new · /новый · /reset · /сброс — начать новый разговор\n"
        f"/compact · /сжать — вручную сжать память (HOT→WARM→COLD)\n"
        f"/tasks · /задачи — последние 10 задач этого агента\n"
        f"/createbot · /создатьбота &lt;name&gt; — "
        f"создать нового бота через BotFather и добавить в конфиг",
        parse_mode="HTML",
    )


async def handle_stop(
    message: Message,
    agent_name: str,
    active_tasks: ActiveTasks,
    command: CommandObject | None = None,
) -> None:
    """Stop the active turn on an agent.

    In a private chat (or when the user explicitly @-mentioned a bot in
    a group) we execute directly against the responding agent — the user
    is already in the right context. In a group with no @-mention only
    the orchestrator with ``group_require_mention=False`` reaches this
    handler; we show an inline picker so the operator can choose WHICH
    agent's task to stop without retyping the command with a mention.
    """
    if _should_show_picker(message, command):
        from claude_agent.bot.handlers.agent_picker import send_agent_picker
        await send_agent_picker(message, "stop", responding_agent=agent_name)
        return
    cancelled = await active_tasks.cancel(agent_name, message.chat.id)
    await message.reply("⏹ Останавливаю…" if cancelled else "Нет активного хода.")


def _should_show_picker(
    message: Message, command: CommandObject | None
) -> bool:
    """True if the command came in "bare" (no @bot mention) inside a
    group — that's the case where the agent target is ambiguous."""
    if command is not None and command.mention:
        return False
    return message.chat.type in ("group", "supergroup")


async def handle_status(
    message: Message,
    agent_name: str,
    session_store: SessionStore,
    hot: HotMemory,
    active_tasks: ActiveTasks,
) -> None:
    """One-line-per-agent status for ALL registered agents in this chat.

    Earlier revisions rendered a monospace ``<pre>`` table with HOT/WARM/COLD
    memory sizes, the session id, and the model — too many columns. In real
    Telegram (especially mobile) the table wrapped and the layout fell apart.
    This revision drops everything but the three things the operator actually
    needs at-a-glance:

        <icon> <agent_name> — <model> — <state>

    where ``icon`` and ``state`` agree:

        ●  активен   — has an in-flight turn (regular OR dispatched)
        ○  idle      — no active work

    ``agent_name`` is the bot that received this very ``/status``; it's
    kept in the signature for callsite uniformity but is intentionally
    NOT used to flag the row specially. Earlier revisions printed
    "⟳ отвечает" next to it, but ``/status`` itself doesn't register in
    ``ActiveTasks`` — and in a group with ``group_require_mention=false``
    only the orchestrator ever sees a bare ``/status``, which meant the
    orchestrator was permanently mislabelled as responding even when
    completely idle. Activity now reflects real in-flight work.

    Memory/session inspection moved out of the operator-facing surface;
    those still live on the handles for ``/compact`` and Mini App if anyone
    wants them later.
    """
    from claude_agent.runner.agent_registry import AgentRegistry

    chat_id = message.chat.id
    names = AgentRegistry.names()
    if not names:
        await message.answer("Нет зарегистрированных агентов.")
        return

    async def _collect(name: str) -> dict | None:
        """Pull the three fields we care about for one agent. Per-field
        try/except keeps a single broken handle from blanking the whole
        listing — same defensive style as before, just smaller surface."""
        handle = AgentRegistry.get(name)
        if handle is None:
            return None
        try:
            active = await handle.active_tasks.is_active(name, chat_id)
        except Exception:  # noqa: BLE001
            active = False
        # Read model straight from AgentConfig — that's the value actually
        # passed into run_turn(model=...), so /status mirrors exactly what
        # the agent's next turn will use.
        model = getattr(handle.cfg, "model", "") or ""
        return {"name": name, "active": active, "model": model}

    rows = [r for r in await asyncio.gather(*(_collect(n) for n in names)) if r]
    if not rows:
        await message.answer("Нет зарегистрированных агентов.")
        return

    def _short_model(raw: str) -> str:
        """``claude-sonnet-4-6`` → ``sonnet 4.6``,
        ``claude-opus-4-7`` → ``opus 4.7``, etc. Unknown patterns fall back
        to a truncated raw id so a misconfigured agent doesn't break the
        whole listing."""
        if not raw:
            return "—"
        toks = raw.lower().split("-")
        family = next(
            (t for t in toks if t in {"opus", "sonnet", "haiku"}), None
        )
        if family is not None:
            i = toks.index(family)
            digits: list[str] = []
            for tok in toks[i + 1 : i + 4]:
                if tok.isdigit():
                    digits.append(tok)
                else:
                    break
            return f"{family} {'.'.join(digits)}" if digits else family
        return raw if len(raw) <= 22 else raw[:21] + "…"

    # Per-row classification reflects real in-flight work only. The bot
    # that handled this very `/status` is NOT marked specially — the
    # operator can see whose reply they're reading directly in chat, and
    # conflating "received /status" with "currently working" produced a
    # permanent false-positive on the orchestrator in groups (only it
    # sees bare `/status` because of group_require_mention=False).
    _ = agent_name  # kept for callsite signature compatibility
    lines: list[str] = [
        f"🤖 Агенты · <b>{len(rows)}</b> · чат <code>{_html.escape(str(chat_id))}</code>",
        "",
    ]
    for r in rows:
        if r["active"]:
            icon, state = "●", "активен"
        else:
            icon, state = "○", "idle"
        name_safe = _html.escape(r["name"])
        model_safe = _html.escape(_short_model(r["model"]))
        lines.append(f"{icon} <b>{name_safe}</b> — {model_safe} — {state}")
    lines.append("")
    lines.append("<i>● активен · ○ idle</i>")

    await message.answer("\n".join(lines), parse_mode="HTML")


async def handle_reset(
    message: Message,
    agent_name: str,
    session_store: SessionStore,
    command: CommandObject | None = None,
) -> None:
    if _should_show_picker(message, command):
        from claude_agent.bot.handlers.agent_picker import send_agent_picker
        await send_agent_picker(message, "new", responding_agent=agent_name)
        return
    await session_store.clear(agent_name, message.chat.id)
    await message.reply("🔄 Сессия очищена. Следующий ход начнёт новый разговор.")


async def handle_compact(
    message: Message,
    agent_name: str,
    hot: HotMemory,
    command: CommandObject | None = None,
) -> None:
    """Manual greedy compaction.

    Unlike the scheduled rotation (HOT >24h only), `/compact` is interactive
    and goes "all-in" — every HOT entry is sent to Sonnet for one-line
    summarisation, regardless of age. Designed for: "I just finished a
    session, distil it now, don't wait until 05:00 UTC".

    The rotation chain stays the same after: WARM >14d → COLD, COLD >5KB →
    archive. Those don't use LLM and only fire if something actually qualifies.

    In groups without an explicit @-mention we show the agent picker —
    compaction is per-agent and the responder isn't necessarily the
    target. The picker's callback re-runs this same pipeline against
    the chosen agent's ``hot`` handle.
    """
    if _should_show_picker(message, command):
        from claude_agent.bot.handlers.agent_picker import send_agent_picker
        await send_agent_picker(message, "compact", responding_agent=agent_name)
        return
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
    """Register message handlers for bot commands.

    Each handler accepts BOTH English and Russian aliases so an operator can
    type whichever feels natural in the moment. ``ignore_case=True`` makes
    casing irrelevant ("/Стоп", "/STOP", "/стоп" all hit the same handler) —
    aiogram casefolds both registered names and incoming command names
    before comparing, which works correctly for Cyrillic.

    Telegram's official ``setMyCommands`` list (BotFather autocomplete)
    only accepts ASCII command names, so the Cyrillic forms won't show up
    in the slash-menu UI — they're still delivered to the bot when typed
    manually, which is what the operator asked for.
    """
    router = Router(name="commands")
    router.message.register(handle_start, CommandStart())
    router.message.register(
        handle_help, Command("help", "помощь", ignore_case=True)
    )
    router.message.register(
        handle_stop, Command("stop", "стоп", ignore_case=True)
    )
    router.message.register(
        handle_status, Command("status", "статус", ignore_case=True)
    )
    router.message.register(
        handle_reset,
        Command("new", "reset", "новый", "сброс", ignore_case=True),
    )
    router.message.register(
        handle_compact, Command("compact", "сжать", ignore_case=True)
    )
    router.message.register(
        handle_tasks, Command("tasks", "задачи", ignore_case=True)
    )
    return router
