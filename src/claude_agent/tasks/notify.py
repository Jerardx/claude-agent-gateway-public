"""Telegram push for terminal task events.

Plugged into :class:`TaskService` as the ``on_terminal`` callback. Looks up
the originating agent via :class:`AgentRegistry` and sends a short status
line back to the chat the task came from. Stays silent for agent-to-agent
tasks (``notify_on_done=False``) and for tasks created without a
``chat_id``.
"""
from __future__ import annotations

from claude_agent.bot.sender import send_response_to_chat
from claude_agent.logging_setup import get_logger
from claude_agent.runner.agent_registry import AgentRegistry
from claude_agent.tasks.models import Task, TaskStatus

log = get_logger("tasks.notify")


_GLYPH = {
    TaskStatus.DONE: "✓",
    TaskStatus.FAILED: "✕",
    TaskStatus.CANCELLED: "⊘",
}


def _format(task: Task) -> str:
    icon = _GLYPH.get(task.status, "·")
    head = f"{icon} Task #{task.id} {task.status.value}: {task.title}"
    if task.status is TaskStatus.DONE and task.result_text:
        snippet = task.result_text.strip().replace("\n", " ")
        if len(snippet) > 240:
            snippet = snippet[:240] + "…"
        return f"{head}\n{snippet}"
    if task.status is TaskStatus.FAILED and task.error_message:
        return f"{head}\nerror: {task.error_message[:200]}"
    return head


async def notify_terminal(task: Task) -> None:
    """Callback for ``TaskService.set_terminal_callback``."""
    if not task.notify_on_done:
        return
    if task.chat_id is None:
        return  # no Telegram context — nothing to send to

    handle = AgentRegistry.get(task.agent)
    if handle is None:
        log.debug(
            "notify_skipped_agent_offline",
            task_id=task.id,
            agent=task.agent,
        )
        return

    try:
        await send_response_to_chat(
            handle.bot,
            chat_id=task.chat_id,
            text=_format(task),
            thread_id=task.thread_id,
        )
    except Exception as e:  # noqa: BLE001
        log.warning(
            "notify_send_failed",
            task_id=task.id,
            agent=task.agent,
            error=str(e),
        )
