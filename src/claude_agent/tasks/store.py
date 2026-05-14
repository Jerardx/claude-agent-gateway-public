"""SQLite-backed persistence for tasks and their audit events.

Style consistent with :mod:`claude_agent.runner.sessions`: raw ``sqlite3``
synchronous calls wrapped in :func:`asyncio.to_thread`; one shared
``gateway.db`` file under ``data/``. Schema is created on ``init()`` via
``CREATE TABLE IF NOT EXISTS`` — no Alembic, no migration framework. Adding
a column later is a small additive ALTER guarded by a try/except, but for
v1 the schema below is final.

The store does **not** enforce status-transition rules — that's
:class:`claude_agent.tasks.service.TaskService`'s job. The store will
happily update any row to any status; the service is the gatekeeper.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from claude_agent.logging_setup import get_logger
from claude_agent.memory.db import open_db
from claude_agent.tasks.models import Task, TaskEvent, TaskStatus

log = get_logger("tasks.store")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT    NOT NULL,
    description     TEXT,
    agent           TEXT    NOT NULL,
    status          TEXT    NOT NULL,
    priority        INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT 'operator',
    chat_id         INTEGER,
    thread_id       INTEGER,
    parent_task_id  INTEGER,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    started_at      TEXT,
    closed_at       TEXT,
    result_text     TEXT,
    error_message   TEXT,
    timeout_sec     INTEGER NOT NULL DEFAULT 600,
    notify_on_done  INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (parent_task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_agent
    ON tasks(status, agent);
CREATE INDEX IF NOT EXISTS idx_tasks_agent_created
    ON tasks(agent, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_parent
    ON tasks(parent_task_id) WHERE parent_task_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS task_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL,
    event_type   TEXT    NOT NULL,
    from_status  TEXT,
    to_status    TEXT,
    actor        TEXT,
    details      TEXT,
    occurred_at  TEXT    NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_task_events_task
    ON task_events(task_id, occurred_at);
"""


def _iso_utc() -> str:
    """Match the format used by sessions.py."""
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _row_to_task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        agent=row["agent"],
        status=TaskStatus(row["status"]),
        priority=row["priority"],
        created_by=row["created_by"],
        chat_id=row["chat_id"],
        thread_id=row["thread_id"],
        parent_task_id=row["parent_task_id"],
        created_at=_parse_iso(row["created_at"]) or datetime.now(timezone.utc),
        updated_at=_parse_iso(row["updated_at"]) or datetime.now(timezone.utc),
        started_at=_parse_iso(row["started_at"]),
        closed_at=_parse_iso(row["closed_at"]),
        result_text=row["result_text"],
        error_message=row["error_message"],
        timeout_sec=row["timeout_sec"],
        notify_on_done=bool(row["notify_on_done"]),
    )


def _row_to_event(row: sqlite3.Row) -> TaskEvent:
    return TaskEvent(
        id=row["id"],
        task_id=row["task_id"],
        event_type=row["event_type"],
        from_status=TaskStatus(row["from_status"]) if row["from_status"] else None,
        to_status=TaskStatus(row["to_status"]) if row["to_status"] else None,
        actor=row["actor"],
        details=row["details"],
        occurred_at=_parse_iso(row["occurred_at"]) or datetime.now(timezone.utc),
    )


class TaskStore:
    """Async wrapper around the SQLite tables."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = asyncio.Lock()

    # ── lifecycle ──────────────────────────────────────────────────────────

    async def init(self) -> None:
        await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        with open_db(self.db_path) as conn:
            conn.executescript(_SCHEMA)

    # ── tasks: create ──────────────────────────────────────────────────────

    async def create(self, task: Task) -> int:
        """Insert a new row, return assigned id."""
        async with self._lock:
            return await asyncio.to_thread(self._create_sync, task)

    def _create_sync(self, task: Task) -> int:
        now = _iso_utc()
        with open_db(self.db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO tasks (
                    title, description, agent, status, priority, created_by,
                    chat_id, thread_id, parent_task_id,
                    created_at, updated_at,
                    timeout_sec, notify_on_done
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.title,
                    task.description,
                    task.agent,
                    task.status.value,
                    task.priority,
                    task.created_by,
                    task.chat_id,
                    task.thread_id,
                    task.parent_task_id,
                    now,
                    now,
                    task.timeout_sec,
                    1 if task.notify_on_done else 0,
                ),
            )
            return int(cur.lastrowid)

    # ── tasks: update ──────────────────────────────────────────────────────

    async def update_status(
        self,
        task_id: int,
        new_status: TaskStatus,
        *,
        result_text: str | None = None,
        error_message: str | None = None,
        set_started_at: bool = False,
        set_closed_at: bool = False,
    ) -> None:
        """Patch status (+ optional result/error/timestamps) on a task row.

        Does NOT validate transitions — the service layer is responsible
        for that. The store just writes whatever it's asked to.
        """
        async with self._lock:
            await asyncio.to_thread(
                self._update_status_sync,
                task_id,
                new_status,
                result_text,
                error_message,
                set_started_at,
                set_closed_at,
            )

    def _update_status_sync(
        self,
        task_id: int,
        new_status: TaskStatus,
        result_text: str | None,
        error_message: str | None,
        set_started_at: bool,
        set_closed_at: bool,
    ) -> None:
        now = _iso_utc()
        sets = ["status = ?", "updated_at = ?"]
        params: list = [new_status.value, now]
        if set_started_at:
            sets.append("started_at = ?")
            params.append(now)
        if set_closed_at:
            sets.append("closed_at = ?")
            params.append(now)
        if result_text is not None:
            sets.append("result_text = ?")
            params.append(result_text)
        if error_message is not None:
            sets.append("error_message = ?")
            params.append(error_message)
        params.append(task_id)
        with open_db(self.db_path) as conn:
            conn.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?",
                params,
            )

    # ── tasks: read ────────────────────────────────────────────────────────

    async def get(self, task_id: int) -> Task | None:
        return await asyncio.to_thread(self._get_sync, task_id)

    def _get_sync(self, task_id: int) -> Task | None:
        with open_db(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return _row_to_task(row) if row else None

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
        """List tasks newest-first, with optional filters.

        ``created_by`` matches the column exactly (e.g. ``"operator"``,
        ``"cartman_cto"``, ``"api"``). ``since`` is inclusive lower bound
        on ``created_at`` — pass a tz-aware datetime; we serialise it to
        an ISO 8601 string for the SQL comparison.
        """
        return await asyncio.to_thread(
            self._list_sync,
            agent,
            status,
            parent_task_id,
            created_by,
            since,
            limit,
            offset,
        )

    def _list_sync(
        self,
        agent: str | None,
        status: TaskStatus | None,
        parent_task_id: int | None,
        created_by: str | None,
        since: datetime | None,
        limit: int,
        offset: int,
    ) -> list[Task]:
        clauses, params = self._build_filter(
            agent=agent,
            status=status,
            parent_task_id=parent_task_id,
            created_by=created_by,
            since=since,
        )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM tasks {where} "
            f"ORDER BY priority DESC, created_at DESC LIMIT ? OFFSET ?"
        )
        params.extend([int(limit), int(offset)])
        with open_db(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_task(r) for r in rows]

    async def count(
        self,
        *,
        agent: str | None = None,
        status: TaskStatus | None = None,
        created_by: str | None = None,
        since: datetime | None = None,
    ) -> int:
        return await asyncio.to_thread(
            self._count_sync, agent, status, created_by, since
        )

    def _count_sync(
        self,
        agent: str | None,
        status: TaskStatus | None,
        created_by: str | None,
        since: datetime | None,
    ) -> int:
        clauses, params = self._build_filter(
            agent=agent,
            status=status,
            created_by=created_by,
            since=since,
        )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with open_db(self.db_path) as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM tasks {where}", params
            ).fetchone()
            return int(row["n"]) if row else 0

    # ── filter builder (shared by list + count + summary) ──────────────────

    @staticmethod
    def _build_filter(
        *,
        agent: str | None = None,
        status: TaskStatus | None = None,
        parent_task_id: int | None = None,
        created_by: str | None = None,
        since: datetime | None = None,
    ) -> tuple[list[str], list]:
        """Translate the shared filter kwargs into ``(WHERE-clauses, params)``.

        Kept in one place so ``list``, ``count``, and ``summary_by_agent``
        can never drift apart on which filters they honour.
        """
        clauses: list[str] = []
        params: list = []
        if agent is not None:
            clauses.append("agent = ?")
            params.append(agent)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if parent_task_id is not None:
            clauses.append("parent_task_id = ?")
            params.append(parent_task_id)
        if created_by is not None:
            clauses.append("created_by = ?")
            params.append(created_by)
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(since.isoformat())
        return clauses, params

    # ── aggregates ─────────────────────────────────────────────────────────

    async def summary_by_agent(
        self,
        *,
        agent: str | None = None,
        created_by: str | None = None,
        since: datetime | None = None,
    ) -> dict[str, dict[str, int]]:
        """Return ``{agent_name: {status: count, ..., "total": N}}``.

        Single SQL ``GROUP BY agent, status`` — cheap regardless of how
        many tasks live in the DB. Used by the ``task_queue`` MCP server's
        ``tasks_summary`` tool so the orchestrator can ask "who has what
        in flight?" in one round trip.
        """
        return await asyncio.to_thread(
            self._summary_by_agent_sync, agent, created_by, since
        )

    def _summary_by_agent_sync(
        self,
        agent: str | None,
        created_by: str | None,
        since: datetime | None,
    ) -> dict[str, dict[str, int]]:
        clauses, params = self._build_filter(
            agent=agent, created_by=created_by, since=since
        )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT agent, status, COUNT(*) AS n FROM tasks {where} "
            f"GROUP BY agent, status"
        )
        out: dict[str, dict[str, int]] = {}
        with open_db(self.db_path) as conn:
            for row in conn.execute(sql, params).fetchall():
                bucket = out.setdefault(row["agent"], {"total": 0})
                bucket[row["status"]] = int(row["n"])
                bucket["total"] += int(row["n"])
        return out

    # ── events ─────────────────────────────────────────────────────────────

    async def add_event(self, event: TaskEvent) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._add_event_sync, event)

    def _add_event_sync(self, event: TaskEvent) -> int:
        with open_db(self.db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO task_events (
                    task_id, event_type, from_status, to_status,
                    actor, details, occurred_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.task_id,
                    event.event_type,
                    event.from_status.value if event.from_status else None,
                    event.to_status.value if event.to_status else None,
                    event.actor,
                    event.details,
                    event.occurred_at.isoformat(),
                ),
            )
            return int(cur.lastrowid)

    async def events_for(self, task_id: int) -> list[TaskEvent]:
        return await asyncio.to_thread(self._events_for_sync, task_id)

    def _events_for_sync(self, task_id: int) -> list[TaskEvent]:
        with open_db(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM task_events WHERE task_id = ? ORDER BY occurred_at",
                (task_id,),
            ).fetchall()
            return [_row_to_event(r) for r in rows]

    # ── maintenance ────────────────────────────────────────────────────────

    async def find_stalled(self, *, now: datetime | None = None) -> list[Task]:
        """Return in-progress tasks whose ``started_at + timeout_sec`` is past.

        Used by the scheduler's periodic stalled-task sweeper.
        """
        return await asyncio.to_thread(self._find_stalled_sync, now or datetime.now(timezone.utc))

    def _find_stalled_sync(self, now: datetime) -> list[Task]:
        with open_db(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status = ? AND started_at IS NOT NULL",
                (TaskStatus.IN_PROGRESS.value,),
            ).fetchall()
            out: list[Task] = []
            for r in rows:
                started = _parse_iso(r["started_at"])
                if not started:
                    continue
                if (now - started).total_seconds() > r["timeout_sec"]:
                    out.append(_row_to_task(r))
            return out
