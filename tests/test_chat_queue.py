from __future__ import annotations

import asyncio

import pytest

from claude_agent.runner.chat_queue import PerChatQueue


@pytest.fixture
async def queue():
    q = PerChatQueue()
    try:
        yield q
    finally:
        await q.close()


async def test_messages_in_same_chat_run_serially(queue):
    order: list[int] = []

    async def slow_work(i: int) -> None:
        await asyncio.sleep(0.05)
        order.append(i)

    await queue.enqueue(42, lambda: slow_work(1))
    await queue.enqueue(42, lambda: slow_work(2))
    await queue.enqueue(42, lambda: slow_work(3))

    for _ in range(50):
        if len(order) == 3:
            break
        await asyncio.sleep(0.02)

    assert order == [1, 2, 3]


async def test_different_chats_run_in_parallel(queue):
    barrier_reached: list[int] = []
    release = asyncio.Event()

    async def work(i: int) -> None:
        barrier_reached.append(i)
        await release.wait()

    await queue.enqueue(1, lambda: work(1))
    await queue.enqueue(2, lambda: work(2))

    for _ in range(50):
        if len(barrier_reached) == 2:
            break
        await asyncio.sleep(0.01)

    assert sorted(barrier_reached) == [1, 2]
    release.set()


async def test_failure_does_not_stall_subsequent_work(queue):
    results: list[str] = []

    async def boom() -> None:
        raise RuntimeError("kaboom")

    async def ok() -> None:
        results.append("ok")

    await queue.enqueue(7, boom)
    await queue.enqueue(7, ok)

    for _ in range(50):
        if results:
            break
        await asyncio.sleep(0.02)

    assert results == ["ok"]


async def test_pending_count(queue):
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow() -> None:
        started.set()
        await release.wait()

    async def fast() -> None:
        return None

    await queue.enqueue(99, slow)
    await started.wait()
    assert queue.pending(99) == 0

    await queue.enqueue(99, fast)
    await queue.enqueue(99, fast)
    assert queue.pending(99) == 2

    release.set()
    for _ in range(50):
        if queue.pending(99) == 0:
            break
        await asyncio.sleep(0.02)
    assert queue.pending(99) == 0
