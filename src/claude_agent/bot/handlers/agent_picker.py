"""Inline-keyboard agent picker for per-agent commands.

Concept
-------
In a group chat with multiple of our bots, a "bare" command like ``/stop``
is ambiguous — which agent's task should be stopped? Historically the
operator had to retype with an explicit ``@bot_username`` mention. That's
annoying on mobile and easy to fat-finger.

This module solves it via two pieces:

1. ``send_agent_picker`` — called from the command handlers in
   :mod:`claude_agent.bot.handlers.commands` when they see a "bare"
   command (no ``@mention``) in a group. It builds an inline keyboard
   listing every registered agent with command-relevant metadata
   (activity for ``/stop``, memory size for ``/compact``, session
   shortid for ``/new``) and posts it. The keyboard uses
   ``callback_data`` of the form ``"ag:<cmd>:<agent>"``; a final row
   has ``"ag:cancel"``.

2. ``on_agent_pick`` — the callback handler. Parses the data, looks up
   the target agent via :class:`AgentRegistry`, executes the action
   against THAT agent's handles (active_tasks, hot, session_store —
   NOT the responding bot's), and edits the picker message to show the
   result. "Cancel" deletes the picker.

Why only one bot ever ends up showing the picker
-------------------------------------------------
In a group, "bare" commands (no @mention) only reach bots configured
with ``group_require_mention=false``. By convention that flag is set
on the orchestrator (``cartman_cto``) only — the rest stay silent
without an explicit mention. So the picker naturally surfaces from
the orchestrator without coordination logic on our side.
"""
from __future__ import annotations

import asyncio
import html as _html

from aiogram import F, Router
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from claude_agent.logging_setup import get_logger
from claude_agent.memory.cold import ColdMemory
from claude_agent.memory.compress import (
    archive_cold,
    rotate_warm_to_cold,
    trim_hot_to_warm,
)
from claude_agent.memory.warm import WarmMemory
from claude_agent.runner.agent_registry import AgentHandle, AgentRegistry

log = get_logger("bot.agent_picker")

# Commands the picker handles. Listed centrally so adding a new one is a
# one-line change here plus a builder/action pair below.
PICKER_COMMANDS: frozenset[str] = frozenset({"stop", "compact", "new"})

# Telegram limits callback_data to 64 bytes — short prefix to stay well under.
_PREFIX = "ag:"
_CANCEL_DATA = "ag:cancel"


# ── metadata collection ─────────────────────────────────────────────────────


async def _collect_meta(name: str, chat_id: int) -> dict | None:
    """Read the per-agent fields each builder might use.

    Returns ``None`` if the agent vanished from the registry between
    listing and reading — caller filters those out so we never show a
    button for a dead agent.
    """
    handle = AgentRegistry.get(name)
    if handle is None:
        return None
    try:
        active = await handle.active_tasks.is_active(name, chat_id)
    except Exception:  # noqa: BLE001
        active = False
    try:
        stats = await handle.hot.stats()
        hot_kb = int((stats.get("size_bytes", 0) or 0)) // 1024
        hot_count = int(stats.get("count", 0) or 0)
    except Exception:  # noqa: BLE001
        hot_kb, hot_count = 0, 0
    try:
        warm_kb = (
            await WarmMemory(handle.hot.workspace).size_bytes()
        ) // 1024
    except Exception:  # noqa: BLE001
        warm_kb = 0
    try:
        sid = await handle.session_store.get(name, chat_id)
    except Exception:  # noqa: BLE001
        sid = None
    return {
        "name": name,
        "handle": handle,
        "active": active,
        "hot_kb": hot_kb,
        "hot_count": hot_count,
        "warm_kb": warm_kb,
        "sid": sid,
    }


async def _collect_all(chat_id: int) -> list[dict]:
    """Gather metadata for every registered agent, in registry order.

    ``asyncio.gather`` so adding agents doesn't make the picker take
    proportionally longer to render.
    """
    names = AgentRegistry.names()
    rows = await asyncio.gather(*(_collect_meta(n, chat_id) for n in names))
    return [r for r in rows if r is not None]


# ── keyboard builders ───────────────────────────────────────────────────────


def _cancel_row() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text="❌ Отмена", callback_data=_CANCEL_DATA)]


def _kb_one_per_row(buttons: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    """One button per row + a final cancel row. Reads cleanly on mobile
    where horizontal real estate is tight."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[b] for b in buttons] + [_cancel_row()]
    )


def build_stop_keyboard(
    rows: list[dict], *, responding_agent: str
) -> InlineKeyboardMarkup:
    """For ``/stop``: glyph + name + state. Active agents float up so the
    operator's eye lands on a likely target first."""
    sorted_rows = sorted(
        rows, key=lambda r: (0 if r["active"] else 1, r["name"])
    )
    buttons = []
    for r in sorted_rows:
        # The responding bot (usually cartman_cto) is by definition "busy"
        # right now — it's processing the /stop. Show it distinctly so
        # users don't mistake it for a normal active task.
        if r["name"] == responding_agent:
            label = f"⟳ {r['name']} · отвечает"
        elif r["active"]:
            label = f"● {r['name']} · активен"
        else:
            label = f"○ {r['name']} · idle"
        buttons.append(
            InlineKeyboardButton(text=label, callback_data=f"{_PREFIX}stop:{r['name']}")
        )
    return _kb_one_per_row(buttons)


def build_compact_keyboard(rows: list[dict]) -> InlineKeyboardMarkup:
    """For ``/compact``: name + HOT/WARM sizes. Agents with the most HOT
    bytes go to the top — they're the most likely candidates for manual
    compaction."""
    sorted_rows = sorted(rows, key=lambda r: -r["hot_kb"])
    buttons = []
    for r in sorted_rows:
        # Compact display: "name · HOT 2K · WARM 8K" stays under 64
        # bytes for any reasonable agent name (≤ ~20 chars).
        label = (
            f"{r['name']} · HOT {r['hot_kb']}K · WARM {r['warm_kb']}K"
        )
        buttons.append(
            InlineKeyboardButton(
                text=label, callback_data=f"{_PREFIX}compact:{r['name']}"
            )
        )
    return _kb_one_per_row(buttons)


def build_new_keyboard(rows: list[dict]) -> InlineKeyboardMarkup:
    """For ``/new``: name + short session id (or "—" if none). Sessions
    with content sort first — clearing a fresh session is a no-op so we
    want operators to notice the real ones."""
    sorted_rows = sorted(rows, key=lambda r: (0 if r["sid"] else 1, r["name"]))
    buttons = []
    for r in sorted_rows:
        sid_label = (r["sid"][:8] + "…") if r["sid"] else "—"
        label = f"{r['name']} · сессия {sid_label}"
        buttons.append(
            InlineKeyboardButton(
                text=label, callback_data=f"{_PREFIX}new:{r['name']}"
            )
        )
    return _kb_one_per_row(buttons)


_BUILDERS = {
    "stop": build_stop_keyboard,
    "compact": build_compact_keyboard,
    "new": build_new_keyboard,
}


_PROMPTS = {
    "stop": "⏹ <b>Какому агенту остановить активный ход?</b>",
    "compact": "📦 <b>У какого агента сжать память?</b>",
    "new": "🔄 <b>У какого агента начать новый разговор?</b>",
}


# ── public entry from command handlers ──────────────────────────────────────


async def send_agent_picker(message: Message, command: str, *, responding_agent: str) -> None:
    """Build and post the picker for ``command``.

    Called from the command handlers in :mod:`commands` when they see a
    bare command in a group context. The handler returns afterwards;
    the rest happens via :func:`on_agent_pick`.
    """
    if command not in PICKER_COMMANDS:
        # Defensive — the handlers should only call us for known commands.
        log.warning("agent_picker_unknown_command", command=command)
        return

    rows = await _collect_all(message.chat.id)
    if not rows:
        await message.reply("Нет зарегистрированных агентов.")
        return

    builder = _BUILDERS[command]
    kb_args: dict = {}
    if command == "stop":
        kb_args["responding_agent"] = responding_agent
    kb = builder(rows, **kb_args)
    await message.reply(
        _PROMPTS[command], reply_markup=kb, parse_mode="HTML"
    )


# ── callback handler ────────────────────────────────────────────────────────


def _parse_data(raw: str) -> tuple[str, str | None]:
    """``ag:stop:kyle_research`` → ``("stop", "kyle_research")``.
    ``ag:cancel`` → ``("cancel", None)``. Returns ``("", None)`` on garbage."""
    if not raw.startswith(_PREFIX):
        return "", None
    body = raw[len(_PREFIX) :]
    parts = body.split(":", 1)
    if not parts:
        return "", None
    cmd = parts[0]
    target = parts[1] if len(parts) > 1 else None
    return cmd, target


async def _do_stop(handle: AgentHandle, chat_id: int) -> str:
    cancelled = await handle.active_tasks.cancel(handle.name, chat_id)
    if cancelled:
        return f"⏹ <b>{_html.escape(handle.name)}</b> · остановлен"
    return f"<b>{_html.escape(handle.name)}</b> · нет активного хода"


async def _do_compact(handle: AgentHandle, chat_id: int) -> str:
    """Run the same HOT→WARM→COLD chain as :func:`handle_compact`. We
    duplicate the orchestration here (rather than calling the existing
    handler) because that handler is wired against ``message.bot`` /
    middleware-injected handles, which point at the wrong agent in our
    case."""
    hot = handle.hot
    workspace = hot.workspace
    warm = WarmMemory(workspace)
    cold = ColdMemory(workspace)
    await warm.init()
    await cold.init()
    trim = await trim_hot_to_warm(hot, warm, age_hours=0)
    rot = await rotate_warm_to_cold(warm, cold)
    arch = await archive_cold(cold)

    llm_count = trim.get("compressed_by_llm", 0)
    moved = trim.get("moved", 0)
    if moved and llm_count == moved:
        hot_line = f"HOT→WARM: {moved} (LLM: {llm_count}/{moved})"
    elif moved and llm_count:
        hot_line = (
            f"HOT→WARM: {moved} (LLM: {llm_count}/{moved}, остальные fallback)"
        )
    elif moved:
        hot_line = f"HOT→WARM: {moved} (LLM недоступен, fallback)"
    else:
        hot_line = "HOT→WARM: 0 (HOT пуст)"
    parts = [hot_line, f"WARM→COLD: {rot.get('moved', 0)}"]
    if arch.get("archived"):
        parts.append(f"archive: {arch['archived']}")
    body = "\n".join(parts)
    return (
        f"📦 <b>{_html.escape(handle.name)}</b> · сжатие выполнено\n{body}"
    )


async def _do_new(handle: AgentHandle, chat_id: int) -> str:
    await handle.session_store.clear(handle.name, chat_id)
    return (
        f"🔄 <b>{_html.escape(handle.name)}</b> · сессия очищена. "
        f"Следующий ход начнёт новый разговор."
    )


_ACTIONS = {
    "stop": _do_stop,
    "compact": _do_compact,
    "new": _do_new,
}


async def on_agent_pick(cb: CallbackQuery) -> None:
    """Handle a button press from the picker keyboard.

    Branches:
      * cancel → delete the picker message, no further work
      * known command → execute the matching ``_do_*`` against the
        target agent's handle, edit the picker into a result line
      * unknown / malformed callback_data → ack with an error toast
        but leave the message intact so the operator can re-pick
    """
    data = cb.data or ""
    cmd, target = _parse_data(data)
    msg = cb.message

    if cmd == "cancel":
        try:
            if msg is not None:
                await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        await cb.answer("Отменено")
        return

    if cmd not in _ACTIONS or not target:
        await cb.answer("⚠️ Не распознан выбор", show_alert=False)
        return

    handle = AgentRegistry.get(target)
    if handle is None:
        await cb.answer(
            f"Агент '{target}' не зарегистрирован", show_alert=True
        )
        return

    # Long-running actions (/compact via Sonnet) — let Telegram know we
    # got the press so the spinner doesn't sit on the button forever.
    await cb.answer()

    chat_id = msg.chat.id if msg is not None else 0
    try:
        result_html = await _ACTIONS[cmd](handle, chat_id)
    except Exception as e:  # noqa: BLE001
        log.exception(
            "agent_picker_action_failed",
            command=cmd,
            target=target,
            error=str(e),
        )
        result_html = (
            f"⚠️ <b>{_html.escape(target)}</b> · "
            f"ошибка: {_html.escape(type(e).__name__)}: {_html.escape(str(e))}"
        )

    if msg is not None:
        try:
            await msg.edit_text(result_html, parse_mode="HTML")
        except Exception:  # noqa: BLE001
            # If the edit fails (e.g. message too old) we still want the
            # operator to see the outcome — fall back to a fresh reply.
            try:
                await msg.answer(result_html, parse_mode="HTML")
            except Exception:  # noqa: BLE001
                pass


def build_router() -> Router:
    router = Router(name="agent_picker")
    router.callback_query.register(on_agent_pick, F.data.startswith(_PREFIX))
    return router


__all__ = [
    "PICKER_COMMANDS",
    "build_compact_keyboard",
    "build_new_keyboard",
    "build_router",
    "build_stop_keyboard",
    "on_agent_pick",
    "send_agent_picker",
]
