"""Per-chat FIFO queue.

Without this queue, two messages from the same chat would race each other:
each enters its own asyncio task, both call run_turn() with the same
session_id, and Claude's CLI sees parallel `--resume` against one session.
The result is unpredictable — sometimes one reply covers both questions,
sometimes the second answer disappears.

With this queue, messages from the same (agent, chat_id) are serialised:
the second message waits in the queue until the first turn completes.
Different chats stay parallel — one slow conversation does not stall others.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from claude_agent.logging_setup import get_logger

log = get_logger("runner.queue")

WorkFn = Callable[[], Awaitable[None]]


class PerChatQueue:
    """One instance per agent in `run_agent()`. Key is chat_id."""

    def __init__(self) -> None:
        self._queues: dict[int, asyncio.Queue[WorkFn]] = {}
        self._workers: dict[int, asyncio.Task] = {}
        self._lock = asyncio.Lock()

    async def enqueue(self, chat_id: int, work: WorkFn) -> int:
        """Append `work` to this chat's queue. Returns queue depth AFTER append."""
        async with self._lock:
            if chat_id not in self._queues:
                self._queues[chat_id] = asyncio.Queue()
                self._workers[chat_id] = asyncio.create_task(
                    self._worker(chat_id), name=f"chat-q-{chat_id}"
                )
            queue = self._queues[chat_id]
        await queue.put(work)
        return queue.qsize()

    def pending(self, chat_id: int) -> int:
        q = self._queues.get(chat_id)
        return q.qsize() if q else 0

    async def _worker(self, chat_id: int) -> None:
        queue = self._queues[chat_id]
        try:
            while True:
                work = await queue.get()
                try:
                    await work()
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.exception("queue_work_failed", chat_id=chat_id, error=str(e))
                finally:
                    queue.task_done()
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        """Cancel all worker tasks. Use in shutdown / test teardown."""
        async with self._lock:
            tasks = list(self._workers.values())
            self._workers.clear()
            self._queues.clear()
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
