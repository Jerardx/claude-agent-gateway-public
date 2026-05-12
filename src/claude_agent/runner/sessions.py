"""Per-(agent, chat_id) session-id registry stored in gateway.db.

Used to resume Claude SDK conversations across process restarts. The actual
conversation state lives inside Claude's own session storage; we only remember
which session_id maps to which chat.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from claude_agent.logging_setup import get_logger
from claude_agent.memory.db import open_db

log = get_logger("runner.sessions")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    agent       TEXT    NOT NULL,
    chat_id     INTEGER NOT NULL,
    session_id  TEXT    NOT NULL,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    PRIMARY KEY (agent, chat_id)
);
"""


class SessionStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = asyncio.Lock()

    async def init(self) -> None:
        await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        with open_db(self.db_path) as conn:
            conn.executescript(_SCHEMA)

    async def get(self, agent: str, chat_id: int) -> str | None:
        return await asyncio.to_thread(self._get_sync, agent, chat_id)

    def _get_sync(self, agent: str, chat_id: int) -> str | None:
        with open_db(self.db_path) as conn:
            row = conn.execute(
                "SELECT session_id FROM sessions WHERE agent=? AND chat_id=?",
                (agent, chat_id),
            ).fetchone()
            return row["session_id"] if row else None

    async def save(self, agent: str, chat_id: int, session_id: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save_sync, agent, chat_id, session_id)

    def _save_sync(self, agent: str, chat_id: int, session_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with open_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO sessions (agent, chat_id, session_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (agent, chat_id) DO UPDATE SET
                    session_id = excluded.session_id,
                    updated_at = excluded.updated_at
                """,
                (agent, chat_id, session_id, now, now),
            )

    async def clear(self, agent: str, chat_id: int) -> None:
        async with self._lock:
            await asyncio.to_thread(self._clear_sync, agent, chat_id)

    def _clear_sync(self, agent: str, chat_id: int) -> None:
        with open_db(self.db_path) as conn:
            conn.execute(
                "DELETE FROM sessions WHERE agent=? AND chat_id=?", (agent, chat_id)
            )
