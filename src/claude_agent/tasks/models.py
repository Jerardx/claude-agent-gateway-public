"""Domain models for the persistent task queue.

These are plain Pydantic models, not SQLAlchemy/SQLModel — we keep raw SQL
in :mod:`claude_agent.tasks.store` for consistency with
:mod:`claude_agent.runner.sessions`. Models exist so:

* HTTP layer (``api/routes``) can serialise to/from JSON cleanly.
* Service layer (``tasks/service.py``) has typed signatures instead of
  passing untyped dicts around.
* Tests can construct Task instances without hitting the DB.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class TaskStatus(str, Enum):
    """Allowed task states. String values double as the DB column.

    Transition rules (enforced in TaskService):
        pending     → in_progress | cancelled
        in_progress → done | failed | cancelled
        done        → (terminal)
        failed      → (terminal — but the operator can re-dispatch via API)
        cancelled   → (terminal)
    """

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED)


class Task(BaseModel):
    """Persistent task row.

    Most fields are filled in by the service over the task's lifetime —
    ``started_at`` is set when the worker picks it up, ``closed_at`` when it
    terminates (done/failed/cancelled).
    """

    id: int | None = None
    title: str
    description: str | None = None

    agent: str  # owner agent name, matches keys in config/agents.json
    status: TaskStatus = TaskStatus.PENDING
    priority: int = 0  # higher = sooner; ties broken by created_at ASC

    # `created_by` is free-form text: "operator", another agent's name,
    # "scheduler", etc. Lets us filter "show only tasks I asked for" vs
    # "show only inter-agent traffic".
    created_by: str = "operator"

    # Optional context — populated when the task was triggered from a Telegram
    # chat so the agent can post the result back to the same place.
    chat_id: int | None = None
    thread_id: int | None = None

    # Hierarchy. When agent A dispatches a sub-task to agent B, the new task
    # carries the parent's id. Renders as a tree in Mini App.
    parent_task_id: int | None = None

    # Lifecycle timestamps. Stored as ISO 8601 UTC strings in the DB; parsed
    # into datetime here so the rest of the code stays typed.
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    closed_at: datetime | None = None

    # Outcomes.
    result_text: str | None = None
    error_message: str | None = None

    # Behaviour knobs.
    timeout_sec: int = 600
    # Whether the gateway should push a Telegram message to chat_id when the
    # task terminates. Default true for operator-initiated, false for agent →
    # agent (those would spam the chat with internal traffic).
    notify_on_done: bool = True


class TaskEvent(BaseModel):
    """Audit-trail row for a status change.

    Optional but cheap to keep — gives Mini App a "history" tab and helps
    debug stuck transitions. Written by :class:`TaskService` on every
    status update.
    """

    id: int | None = None
    task_id: int
    event_type: str  # "created" | "status_change" | "comment" | "timeout" | ...
    from_status: TaskStatus | None = None
    to_status: TaskStatus | None = None
    actor: str | None = None  # who triggered the event (agent name or "operator")
    details: str | None = None  # short human-readable note
    occurred_at: datetime = Field(default_factory=lambda: datetime.utcnow())
