"""Inter-agent dispatch: run a synthetic turn on a sibling agent.

This is the gateway-side companion of the MCP ``dispatch_to_agent`` tool.
The MCP server (a stdio subprocess) cannot reach the agents' asyncio queues
directly, so it does an HTTP POST to a localhost endpoint; that endpoint
calls :func:`dispatch_turn`, which:

1. Looks up the target agent in :class:`AgentRegistry`.
2. Creates a row in the task queue (``pending``) if a TaskService is
   installed. If the caller already created one (``task_id`` passed in
   from ``api/routes/tasks.py``) we reuse it instead of duplicating.
3. Builds a header (``[Dispatched from sibling agent: ``<from_agent>``]``)
   so the receiving agent knows the call came from a sibling.
4. Enqueues an async work item on the target's ``PerChatQueue`` — same
   queue used by real user messages, so per-chat serialisation and HOT
   memory behave identically.
5. The work item runs :func:`run_turn` and posts the response through
   :func:`send_response_to_chat`. Task transitions to ``in_progress``
   when the worker starts and to ``done``/``failed`` when it returns.

Fire-and-forget: ``dispatch_turn`` does NOT await the turn — it returns
once work is queued. The caller (HTTP route or in-process call) only sees
``{"ok": True, "task_id": N, "queue_depth": M}``. The result is surfaced
through:

* the task row (status + result_text) — readable via ``GET /api/tasks/N``
* the agent's chat reply in Telegram
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

from claude_agent.bot.sender import send_response_to_chat
from claude_agent.logging_setup import get_logger
from claude_agent.runner.agent_registry import AgentRegistry
from claude_agent.runner.claude import run_turn
from claude_agent.tools.mcp_setup import build_mcp_servers

if TYPE_CHECKING:  # pragma: no cover
    from claude_agent.tasks.service import TaskService

log = get_logger("runner.dispatch")

_HEADER = "[Dispatched from sibling agent: {from_agent}]\n\n"

# Module-level service handle, wired by ``__main__`` after construction.
# Optional — when None we fall back to the original behaviour (no task
# bookkeeping), so dispatch keeps working even if the tasks subsystem is
# disabled.
_task_service: "TaskService | None" = None


def set_task_service(svc: "TaskService | None") -> None:
    """Install the TaskService that dispatch should write to.

    Called once from ``__main__.amain`` after the service is built.
    """
    global _task_service
    _task_service = svc


# ── Loop guard ────────────────────────────────────────────────────────────
#
# Two agents can ping-pong with dispatch_to_agent — A asks B who asks A who
# asks B again, indefinitely. LLM agents rarely do this on purpose, but a
# bad prompt or a misunderstanding can trigger it; the cost is real (each
# bounce is a full Claude turn). We track per-pair call history and refuse
# beyond a small budget per minute. The threshold is intentionally lenient —
# tight task chains (10 short dispatches in a minute) still pass; only
# runaway loops trip it.

_LOOP_WINDOW_SEC = 60
_LOOP_MAX_PER_WINDOW = 10
_loop_history: dict[tuple[str, str], deque[float]] = {}
_loop_lock = asyncio.Lock()


async def _check_loop_guard(from_agent: str, target_agent: str) -> str | None:
    """Return an error message if the guard tripped, ``None`` otherwise.

    Sliding window per (caller, callee) pair. Uses ``time.monotonic`` so
    it survives wall-clock skew but resets on process restart — that's
    fine, gateway-restart is already a hard reset for everything else.
    """
    now = time.monotonic()
    key = (from_agent, target_agent)
    async with _loop_lock:
        history = _loop_history.setdefault(key, deque())
        cutoff = now - _LOOP_WINDOW_SEC
        while history and history[0] < cutoff:
            history.popleft()
        if len(history) >= _LOOP_MAX_PER_WINDOW:
            return (
                f"dispatch loop guard: {from_agent} → {target_agent} called "
                f"{len(history) + 1} times in the last {_LOOP_WINDOW_SEC}s "
                f"(limit {_LOOP_MAX_PER_WINDOW}). Aborting to prevent runaway."
            )
        history.append(now)
        return None


def _title_from_message(message: str, max_chars: int = 80) -> str:
    flat = " ".join(message.split())
    return flat if len(flat) <= max_chars else flat[: max_chars - 1] + "…"


async def dispatch_turn(
    *,
    target_agent: str,
    message: str,
    chat_id: int,
    thread_id: int | None,
    from_agent: str,
    task_id: int | None = None,
) -> dict:
    """Enqueue a synthetic turn on ``target_agent``. Returns status dict.

    ``task_id`` — if the caller (HTTP create-task endpoint) already created
    a Task row, pass its id to attach the dispatch to it. Otherwise we
    create a new task automatically (when a TaskService is wired).
    """
    handle = AgentRegistry.get(target_agent)
    if handle is None:
        return {
            "ok": False,
            "error": f"agent '{target_agent}' not registered",
            "available": AgentRegistry.names(),
        }
    text = (message or "").strip()
    if not text:
        return {"ok": False, "error": "message is empty"}

    guard_err = await _check_loop_guard(from_agent, target_agent)
    if guard_err:
        log.warning(
            "dispatch_loop_guard_tripped",
            from_agent=from_agent,
            target=target_agent,
        )
        return {"ok": False, "error": guard_err, "loop_guard": True}

    # Create or reuse the Task row. Inter-agent dispatch defaults to
    # notify_on_done=False because chatter between agents shouldn't spam
    # the operator's chat with "task done" pings.
    task_attached: int | None = task_id
    if _task_service is not None and task_attached is None:
        try:
            t = await _task_service.create(
                title=_title_from_message(text),
                description=text,
                agent=target_agent,
                created_by=from_agent,
                chat_id=chat_id,
                thread_id=thread_id,
                notify_on_done=False,
            )
            task_attached = t.id
        except Exception as e:  # noqa: BLE001
            # Task bookkeeping failure must not block dispatch.
            log.warning("task_create_failed_continuing", error=str(e))

    prompt = _HEADER.format(from_agent=from_agent) + text

    async def _run_dispatched_turn() -> None:
        try:
            if _task_service is not None and task_attached is not None:
                try:
                    await _task_service.mark_in_progress(
                        task_attached, actor=handle.name
                    )
                except (LookupError, ValueError) as e:
                    log.warning(
                        "task_in_progress_failed",
                        task_id=task_attached,
                        error=str(e),
                    )

            resume_sid = await handle.session_store.get(handle.name, chat_id)
            try:
                bot_token = handle.cfg.resolve_token()
            except Exception:  # noqa: BLE001
                bot_token = None

            gw = handle.settings.gateway
            dispatch_url = (
                f"http://127.0.0.1:{gw.webhook_port}/internal/dispatch"
                if gw.webhook_enabled
                else None
            )

            # Wrap run_turn in an asyncio.Task and register it with the
            # agent's ActiveTasks so /status reflects the in-flight dispatched
            # turn and /stop can cancel it — exactly like user-initiated
            # turns in bot/processor.py. Without this, the worker awaits
            # run_turn inline and the agent looks idle from the outside even
            # though TaskService has the row at in_progress.
            turn_task = asyncio.create_task(
                run_turn(
                    prompt=prompt,
                    cwd=handle.cfg.workspace,
                    model=handle.cfg.model,
                    system_prompt=(
                        handle.cfg.system_reminder_group
                        if (chat_id < 0)
                        else handle.cfg.system_reminder_private
                    ) or None,
                    env=handle.cfg.env,
                    resume_session_id=resume_sid,
                    mcp_servers=build_mcp_servers(
                        handle.cfg.mcp_servers,
                        bot_token=bot_token,
                        agent_name=handle.name,
                        dispatch_url=dispatch_url,
                        dispatch_token=(gw.webhook_token or None),
                    ),
                    permission_mode=handle.cfg.permission_mode or None,
                    allowed_tools=handle.cfg.allowed_tools or None,
                    disallowed_tools=handle.cfg.disallowed_tools or None,
                    on_event=None,
                    on_partial_text=None,
                ),
                name=f"dispatched-turn-{handle.name}-{chat_id}",
            )
            await handle.active_tasks.register(handle.name, chat_id, turn_task)

            try:
                response, new_sid = await turn_task
            except asyncio.CancelledError:
                # Operator pressed /stop (or cancellation propagated from the
                # chat-queue worker). Move the task row to cancelled and
                # acknowledge in chat. Re-raise NOT needed — we want the
                # worker to keep draining the queue for this chat.
                log.info(
                    "dispatch_turn_cancelled",
                    target=handle.name,
                    from_agent=from_agent,
                    chat_id=chat_id,
                    task_id=task_attached,
                )
                if _task_service is not None and task_attached is not None:
                    try:
                        await _task_service.cancel(
                            task_attached, actor=handle.name
                        )
                    except (LookupError, ValueError) as e:
                        log.warning(
                            "task_cancel_failed",
                            task_id=task_attached,
                            error=str(e),
                        )
                try:
                    await send_response_to_chat(
                        handle.bot,
                        chat_id=chat_id,
                        text="⏹ Остановлено.",
                        thread_id=thread_id,
                    )
                except Exception:  # noqa: BLE001
                    pass
                return

            if new_sid and new_sid != resume_sid:
                await handle.session_store.save(handle.name, chat_id, new_sid)

            await send_response_to_chat(
                handle.bot,
                chat_id=chat_id,
                text=response,
                reply_to_message_id=None,
                thread_id=thread_id,
            )

            try:
                await handle.hot.append(
                    chat_id=chat_id,
                    source_tag=f"dispatched_from_{from_agent}",
                    user_text=text,
                    agent_text=response,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("dispatched_hot_append_failed", error=str(e))

            if _task_service is not None and task_attached is not None:
                try:
                    await _task_service.mark_done(
                        task_attached,
                        result_text=response,
                        actor=handle.name,
                    )
                except (LookupError, ValueError) as e:
                    log.warning(
                        "task_done_failed",
                        task_id=task_attached,
                        error=str(e),
                    )

            log.info(
                "dispatch_turn_completed",
                target=handle.name,
                from_agent=from_agent,
                chat_id=chat_id,
                thread_id=thread_id,
                response_chars=len(response or ""),
                task_id=task_attached,
            )
        except Exception as e:  # noqa: BLE001
            log.exception("dispatch_turn_failed", target=handle.name, error=str(e))
            if _task_service is not None and task_attached is not None:
                try:
                    await _task_service.mark_failed(
                        task_attached,
                        error_message=f"{type(e).__name__}: {e}",
                        actor=handle.name,
                    )
                except Exception:  # noqa: BLE001
                    pass
            try:
                await send_response_to_chat(
                    handle.bot,
                    chat_id=chat_id,
                    text=f"⚠️ dispatch_to_agent failed: {type(e).__name__}: {e}",
                    thread_id=thread_id,
                )
            except Exception:  # noqa: BLE001
                pass

    queue_depth = await handle.chat_queue.enqueue(chat_id, _run_dispatched_turn)
    log.info(
        "dispatch_enqueued",
        target=handle.name,
        from_agent=from_agent,
        chat_id=chat_id,
        thread_id=thread_id,
        queue_depth=queue_depth,
        message_chars=len(text),
        task_id=task_attached,
    )
    return {
        "ok": True,
        "queued": True,
        "target": handle.name,
        "chat_id": chat_id,
        "thread_id": thread_id,
        "queue_depth": queue_depth,
        "task_id": task_attached,
    }


__all__ = ["dispatch_turn", "set_task_service"]

_ = Path  # keep static analysers happy with the legacy import
