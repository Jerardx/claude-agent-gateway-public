"""Persistent task queue for the ClaudeAgent gateway.

Task queue ≠ ``runner/chat_queue.py``:

* :class:`claude_agent.runner.chat_queue.PerChatQueue` is an **in-memory**
  FIFO that serialises concurrent runs for one chat. It exists to avoid
  Claude SDK races on a shared session_id and disappears at process exit.
* The task queue here is **persistent** (SQLite, ``data/gateway.db``) and
  user-facing. Each row tracks ``status`` (``pending`` → ``in_progress`` →
  ``done`` / ``failed`` / ``cancelled``), the agent that owns it, who
  created it, and the resulting text. This is the layer Mini App and the
  ``/tasks`` Telegram command read from.

Public surface:

* :class:`Task`, :class:`TaskStatus` — domain models
* :class:`TaskStore` — CRUD over SQLite (style aligned with ``sessions.py``)
* :class:`TaskService` — workflow rules: create, start, complete, fail,
  cancel — plus notifier hooks
"""
from claude_agent.tasks.models import Task, TaskStatus, TaskEvent
from claude_agent.tasks.service import TaskService
from claude_agent.tasks.store import TaskStore

__all__ = ["Task", "TaskStatus", "TaskEvent", "TaskService", "TaskStore"]
