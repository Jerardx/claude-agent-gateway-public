from __future__ import annotations

import asyncio

import pytest

from claude_agent.runner.active_tasks import ActiveTasks


async def _sleep(duration: float):
    await asyncio.sleep(duration)


async def test_register_and_active():
    at = ActiveTasks()
    task = asyncio.create_task(_sleep(0.5))
    await at.register("amazon", 1, task)
    assert await at.is_active("amazon", 1) is True
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_cancel_running_task():
    at = ActiveTasks()
    task = asyncio.create_task(_sleep(5.0))
    await at.register("amazon", 1, task)
    cancelled = await at.cancel("amazon", 1)
    assert cancelled is True
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_cancel_returns_false_when_no_task():
    at = ActiveTasks()
    assert await at.cancel("amazon", 1) is False


async def test_done_task_cleans_up_from_registry():
    at = ActiveTasks()
    task = asyncio.create_task(_sleep(0.01))
    await at.register("amazon", 1, task)
    await task
    await asyncio.sleep(0.02)
    assert await at.is_active("amazon", 1) is False


async def test_isolation_between_agents():
    at = ActiveTasks()
    t1 = asyncio.create_task(_sleep(5.0))
    t2 = asyncio.create_task(_sleep(5.0))
    await at.register("amazon", 1, t1)
    await at.register("kaelthas", 1, t2)
    assert await at.cancel("amazon", 1) is True
    assert await at.is_active("kaelthas", 1) is True
    t2.cancel()
    try:
        await t2
    except asyncio.CancelledError:
        pass


async def test_all_active_count():
    at = ActiveTasks()
    t1 = asyncio.create_task(_sleep(5.0))
    t2 = asyncio.create_task(_sleep(5.0))
    await at.register("amazon", 1, t1)
    await at.register("amazon", 2, t2)
    assert await at.all_active("amazon") == 2
    assert await at.all_active("kaelthas") == 0
    t1.cancel()
    t2.cancel()
    try:
        await asyncio.gather(t1, t2)
    except asyncio.CancelledError:
        pass
