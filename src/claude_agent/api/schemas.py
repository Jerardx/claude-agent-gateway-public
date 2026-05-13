"""Pydantic request/response schemas for the public API.

The serialised shape of :class:`claude_agent.tasks.models.Task` is what
Mini App will see — keeping it stable is part of the API contract. To
avoid leaking internal datetime objects we serialise everything via
``model_config`` json mode and isoformat.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from claude_agent.tasks.models import Task, TaskEvent, TaskStatus


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


class TaskOut(BaseModel):
    """Public task representation. Stable for Mini App consumers."""

    model_config = ConfigDict(extra="forbid")

    id: int
    title: str
    description: str | None = None
    agent: str
    status: TaskStatus
    priority: int
    created_by: str
    chat_id: int | None = None
    thread_id: int | None = None
    parent_task_id: int | None = None
    created_at: str
    updated_at: str
    started_at: str | None = None
    closed_at: str | None = None
    result_text: str | None = None
    error_message: str | None = None
    timeout_sec: int
    notify_on_done: bool

    @classmethod
    def of(cls, t: Task) -> "TaskOut":
        return cls(
            id=t.id or 0,
            title=t.title,
            description=t.description,
            agent=t.agent,
            status=t.status,
            priority=t.priority,
            created_by=t.created_by,
            chat_id=t.chat_id,
            thread_id=t.thread_id,
            parent_task_id=t.parent_task_id,
            created_at=t.created_at.isoformat(),
            updated_at=t.updated_at.isoformat(),
            started_at=_iso(t.started_at),
            closed_at=_iso(t.closed_at),
            result_text=t.result_text,
            error_message=t.error_message,
            timeout_sec=t.timeout_sec,
            notify_on_done=t.notify_on_done,
        )


class TaskEventOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int | None
    task_id: int
    event_type: str
    from_status: TaskStatus | None = None
    to_status: TaskStatus | None = None
    actor: str | None = None
    details: str | None = None
    occurred_at: str

    @classmethod
    def of(cls, e: TaskEvent) -> "TaskEventOut":
        return cls(
            id=e.id,
            task_id=e.task_id,
            event_type=e.event_type,
            from_status=e.from_status,
            to_status=e.to_status,
            actor=e.actor,
            details=e.details,
            occurred_at=e.occurred_at.isoformat(),
        )


class TaskCreateIn(BaseModel):
    """Inputs for ``POST /api/tasks`` (operator creating a task manually)."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    agent: str = Field(min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=4000)
    priority: int = 0
    chat_id: int | None = None
    thread_id: int | None = None
    timeout_sec: int = Field(default=600, ge=30, le=7200)
    # created_by is filled server-side from auth context, NOT trusted from request.


class TaskPatchIn(BaseModel):
    """Inputs for ``PATCH /api/tasks/{id}`` (cancel, edit priority, etc.)."""

    model_config = ConfigDict(extra="forbid")

    action: str  # "cancel" — the only supported action for v1
