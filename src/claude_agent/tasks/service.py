"""Business rules for the task queue.

The store handles SQL; this service handles **what's allowed** and **what
happens next**:

* status transitions are validated here (e.g. ``done`` cannot move to
  ``in_progress``);
* every transition writes a row into ``task_events`` for the audit trail;
* terminal transitions can trigger a notifier callback (typically a Telegram
  push back to the originating chat — wired up in :mod:`tasks.notify`).

Callers (``dispatch_handler``, ``api/routes/tasks``, ``/tasks`` command)
use this service instead of poking at TaskStore directly. The HTTP layer
and the bot command stay thin.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from claude_agent.logging_setup import get_logger
from claude_agent.tasks.models import Task, TaskEvent, TaskStatus
from claude_agent.tasks.store import TaskStore

log = get_logger("tasks.service")


# Allowed status moves. Source on the left, set of destinations on the
# right. Everything not in this map is rejected with ValueError.
_ALLOWED: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.PENDING: {TaskStatus.IN_PROGRESS, TaskStatus.CANCELLED},
    TaskStatus.IN_PROGRESS: {
        TaskStatus.DONE,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    # Terminal states have no outbound transitions. To "retry" a failed task,
    # the API creates a NEW task with parent_task_id pointing at the failed one.
    TaskStatus.DONE: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


# Callback signature for terminal notifications. The service stays Telegram-
# agnostic — it just announces "task X moved to status Y, here's the payload",
# leaving the actual sending to whoever subscribed.
TerminalCallback = Callable[[Task], Awaitable[None]]


class TaskService:
    def __init__(
        self,
        store: TaskStore,
        *,
        on_terminal: TerminalCallback | None = None,
    ) -> None:
        self.store = store
        self._on_terminal = on_terminal

    def set_terminal_callback(self, cb: TerminalCallback | None) -> None:
        """Wire up (or replace) the notifier hook after construction.

        Useful when the notifier needs the agent registry, which only exists
        after agents start booting — gateway can build the service first and
        attach the callback later.
        """
        self._on_terminal = cb

    # ── creation ───────────────────────────────────────────────────────────

    async def create(
        self,
        *,
        title: str,
        agent: str,
        description: str | None = None,
        priority: int = 0,
        created_by: str = "operator",
        chat_id: int | None = None,
        thread_id: int | None = None,
        parent_task_id: int | None = None,
        timeout_sec: int = 600,
        notify_on_done: bool = True,
    ) -> Task:
        """Create a pending task and write a ``created`` audit event."""
        now = datetime.now(timezone.utc)
        draft = Task(
            title=title.strip() or "(untitled)",
            description=description,
            agent=agent,
            status=TaskStatus.PENDING,
            priority=priority,
            created_by=created_by,
            chat_id=chat_id,
            thread_id=thread_id,
            parent_task_id=parent_task_id,
            created_at=now,
            updated_at=now,
            timeout_sec=timeout_sec,
            notify_on_done=notify_on_done,
        )
        task_id = await self.store.create(draft)
        draft.id = task_id

        await self.store.add_event(
            TaskEvent(
                task_id=task_id,
                event_type="created",
                to_status=TaskStatus.PENDING,
                actor=created_by,
                details=f"agent={agent}, parent={parent_task_id}",
                occurred_at=now,
            )
        )
        log.info(
            "task_created",
            task_id=task_id,
            agent=agent,
            created_by=created_by,
            parent_task_id=parent_task_id,
        )
        return draft

    # ── lifecycle transitions ──────────────────────────────────────────────

    async def mark_in_progress(self, task_id: int, *, actor: str | None = None) -> Task:
        return await self._transition(
            task_id,
            new_status=TaskStatus.IN_PROGRESS,
            actor=actor,
            set_started_at=True,
        )

    async def mark_done(
        self,
        task_id: int,
        *,
        result_text: str | None = None,
        actor: str | None = None,
    ) -> Task:
        return await self._transition(
            task_id,
            new_status=TaskStatus.DONE,
            actor=actor,
            result_text=result_text,
            set_closed_at=True,
        )

    async def mark_failed(
        self,
        task_id: int,
        *,
        error_message: str,
        actor: str | None = None,
    ) -> Task:
        return await self._transition(
            task_id,
            new_status=TaskStatus.FAILED,
            actor=actor,
            error_message=error_message,
            set_closed_at=True,
        )

    async def cancel(self, task_id: int, *, actor: str | None = None) -> Task:
        return await self._transition(
            task_id,
            new_status=TaskStatus.CANCELLED,
            actor=actor,
            set_closed_at=True,
        )

    async def _transition(
        self,
        task_id: int,
        *,
        new_status: TaskStatus,
        actor: str | None,
        result_text: str | None = None,
        error_message: str | None = None,
        set_started_at: bool = False,
        set_closed_at: bool = False,
    ) -> Task:
        task = await self.store.get(task_id)
        if task is None:
            raise LookupError(f"task {task_id} not found")
        if new_status not in _ALLOWED.get(task.status, set()):
            raise ValueError(
                f"illegal transition {task.status.value} → {new_status.value} "
                f"for task {task_id}"
            )

        from_status = task.status
        await self.store.update_status(
            task_id,
            new_status,
            result_text=result_text,
            error_message=error_message,
            set_started_at=set_started_at,
            set_closed_at=set_closed_at,
        )

        await self.store.add_event(
            TaskEvent(
                task_id=task_id,
                event_type="status_change",
                from_status=from_status,
                to_status=new_status,
                actor=actor,
                details=None,
                occurred_at=datetime.now(timezone.utc),
            )
        )

        updated = await self.store.get(task_id)
        assert updated is not None  # we just transitioned it

        log.info(
            "task_transition",
            task_id=task_id,
            from_=from_status.value,
            to=new_status.value,
            actor=actor,
        )

        if new_status.is_terminal and self._on_terminal is not None:
            # Notifier is fire-and-forget — failures here must NOT roll back
            # the transition we just persisted.
            try:
                await self._on_terminal(updated)
            except Exception as e:  # noqa: BLE001
                log.warning("task_terminal_callback_failed", task_id=task_id, error=str(e))

        return updated

    # ── reads (thin pass-throughs) ─────────────────────────────────────────

    async def get(self, task_id: int) -> Task | None:
        return await self.store.get(task_id)

    async def list(
        self,
        *,
        agent: str | None = None,
        status: TaskStatus | None = None,
        parent_task_id: int | None = None,
        created_by: str | None = None,
        since: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Task]:
        return await self.store.list(
            agent=agent,
            status=status,
            parent_task_id=parent_task_id,
            created_by=created_by,
            since=since,
            limit=limit,
            offset=offset,
        )

    async def count(
        self,
        *,
        agent: str | None = None,
        status: TaskStatus | None = None,
        created_by: str | None = None,
        since: datetime | None = None,
    ) -> int:
        return await self.store.count(
            agent=agent,
            status=status,
            created_by=created_by,
            since=since,
        )

    async def summary_by_agent(
        self,
        *,
        agent: str | None = None,
        created_by: str | None = None,
        since: datetime | None = None,
    ) -> dict[str, dict[str, int]]:
        """Per-agent status breakdown. Thin pass-through to the store —
        the read is one GROUP BY query so we don't aggregate in Python."""
        return await self.store.summary_by_agent(
            agent=agent, created_by=created_by, since=since
        )

    async def events_for(self, task_id: int) -> list[TaskEvent]:
        return await self.store.events_for(task_id)

    # ── periodic cleanup ───────────────────────────────────────────────────

    async def reap_stalled(self) -> int:
        """Move tasks past their timeout into ``failed``. Returns count.

        Designed to run from APScheduler every minute or two.
        """
        stalled = await self.store.find_stalled()
        for t in stalled:
            try:
                await self.mark_failed(
                    t.id,  # type: ignore[arg-type]
                    error_message=f"timeout after {t.timeout_sec}s with no completion",
                    actor="scheduler",
                )
            except (LookupError, ValueError):
                continue
        if stalled:
            log.info("reap_stalled", count=len(stalled))
        return len(stalled)
