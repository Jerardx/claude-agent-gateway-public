from __future__ import annotations

import asyncio
import html as _html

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
    """Compact, single-glance status for ALL registered agents in this chat.

    Layout: one Russian-language header line, a monospace ``<pre>`` table
    with one row per agent, and a one-line legend. Designed to stay readable
    in chat even with 6+ agents — the earlier "block per agent" format
    sprawled across 30+ lines for the full South Park team.

    Per-agent reads run via :func:`asyncio.gather` so adding more agents
    doesn't proportionally slow the command down.
    """
    from claude_agent.memory.cold import ColdMemory as _ColdMemory
    from claude_agent.memory.warm import WarmMemory as _WarmMemory
    from claude_agent.runner.agent_registry import AgentRegistry

    chat_id = message.chat.id
    names = AgentRegistry.names()
    if not names:
        await message.answer("Нет зарегистрированных агентов.")
        return

    async def _collect(name: str) -> dict | None:
        """Gather one row of stats; swallow per-field errors so a single
        broken agent doesn't blank the whole table."""
        handle = AgentRegistry.get(name)
        if handle is None:
            return None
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
        # Read model straight from AgentConfig — that's the value actually
        # passed into run_turn(model=...), so a /status reading mirrors
        # exactly what the agent's next turn will use.
        model = getattr(handle.cfg, "model", "") or ""
        return {
            "name": name,
            "active": active,
            "sid": sid,
            "model": model,
            "hot_count": int(stats.get("count", 0) or 0),
            "hot_kb": int((stats.get("size_bytes", 0) or 0)) // 1024,
            "warm_kb": warm_kb,
            "cold_kb": cold_kb,
        }

    rows = [r for r in await asyncio.gather(*(_collect(n) for n in names)) if r]
    if not rows:
        await message.answer("Нет зарегистрированных агентов.")
        return

    def _fmt_kb(kb: int) -> str:
        # "—" instead of "0K" so a fresh agent's row reads as blank rather
        # than a wall of zeroes — keeps the eye on agents that DO have state.
        return f"{kb}K" if kb > 0 else "—"

    def _fmt_hot(count: int, kb: int) -> str:
        if not count and not kb:
            return "—"
        return f"{count}·{kb}K"

    def _short_model(raw: str) -> str:
        """Compact a full Anthropic model id for the table cell.

        ``claude-sonnet-4-6`` → ``sonnet 4.6``,
        ``claude-opus-4-5``   → ``opus 4.5``,
        ``claude-haiku-4-5``  → ``haiku 4.5``.

        For unknown/unusual model strings (older snapshot-style names,
        custom deployments) fall back to the raw value truncated to a
        reasonable cell width so the table doesn't blow up.
        """
        if not raw:
            return "—"
        toks = raw.lower().split("-")
        family = next(
            (t for t in toks if t in {"opus", "sonnet", "haiku"}), None
        )
        if family is not None:
            i = toks.index(family)
            digits = []
            for tok in toks[i + 1 : i + 4]:
                if tok.isdigit():
                    digits.append(tok)
                else:
                    break
            return f"{family} {'.'.join(digits)}" if digits else family
        return raw if len(raw) <= 14 else raw[:13] + "…"

    # Marker is two visible columns wide. "→ " for the responding agent,
    # plain "  " otherwise. Keeps every name left-aligned regardless of who
    # replied, which matters in monospace tables.
    marked_names = [
        ("→ " if r["name"] == agent_name else "  ") + r["name"] for r in rows
    ]
    model_cells = [_short_model(r["model"]) for r in rows]

    NAME_W = max(len("Агент") + 2, max(len(s) for s in marked_names))
    MODEL_W = max(len("Модель"), max(len(s) for s in model_cells))
    STAT_W = 4
    SESS_W = 9
    HOT_W = 9
    SIZE_W = 5

    header = (
        f"{'Агент':<{NAME_W}}  "
        f"{'Модель':<{MODEL_W}}  "
        f"{'Сост':<{STAT_W}}  "
        f"{'Сессия':<{SESS_W}}  "
        f"{'HOT':<{HOT_W}}  "
        f"{'WARM':<{SIZE_W}}  "
        f"{'COLD':<{SIZE_W}}"
    )
    sep = "─" * len(header)

    body: list[str] = [header, sep]
    for r, name_cell, model_cell in zip(
        rows, marked_names, model_cells, strict=True
    ):
        status = "●" if r["active"] else "○"
        sid_cell = (r["sid"][:8] + "…") if r["sid"] else "—"
        body.append(
            f"{name_cell:<{NAME_W}}  "
            f"{model_cell:<{MODEL_W}}  "
            f"{status:<{STAT_W}}  "
            f"{sid_cell:<{SESS_W}}  "
            f"{_fmt_hot(r['hot_count'], r['hot_kb']):<{HOT_W}}  "
            f"{_fmt_kb(r['warm_kb']):<{SIZE_W}}  "
            f"{_fmt_kb(r['cold_kb']):<{SIZE_W}}"
        )

    table = "<pre>" + _html.escape("\n".join(body)) + "</pre>"
    out = [
        f"💬 чат <code>{chat_id}</code> · агентов: <b>{len(rows)}</b>",
        "",
        table,
        "",
        "<i>→ отвечает · ● активен · ○ idle</i>",
    ]
    await message.answer("\n".join(out), parse_mode="HTML")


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
