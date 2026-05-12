"""Per-(agent, chat_id) active task registry — used by /stop to cancel."""
from __future__ import annotations

import asyncio


class ActiveTasks:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._tasks: dict[tuple[str, int], asyncio.Task] = {}

    async def register(self, agent: str, chat_id: int, task: asyncio.Task) -> None:
        async with self._lock:
            self._tasks[(agent, chat_id)] = task

        def _cleanup(_t: asyncio.Task, key: tuple[str, int] = (agent, chat_id)) -> None:
            self._tasks.pop(key, None)

        task.add_done_callback(_cleanup)

    async def cancel(self, agent: str, chat_id: int) -> bool:
        async with self._lock:
            task = self._tasks.get((agent, chat_id))
        if task and not task.done():
            task.cancel()
            return True
        return False

    async def is_active(self, agent: str, chat_id: int) -> bool:
        async with self._lock:
            t = self._tasks.get((agent, chat_id))
        return t is not None and not t.done()

    async def all_active(self, agent: str) -> int:
        async with self._lock:
            return sum(
                1 for (a, _), t in self._tasks.items()
                if a == agent and not t.done()
            )
