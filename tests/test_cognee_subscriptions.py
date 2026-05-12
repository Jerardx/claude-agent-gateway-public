from __future__ import annotations

import pytest

from claude_agent.runner.cognee_subscriptions import CogneeSubscriptionStore


@pytest.fixture
def store(tmp_path):
    return CogneeSubscriptionStore(tmp_path / "gateway.db")


async def test_init_creates_db(store):
    await store.init()
    assert store.db_path.exists()


async def test_get_returns_none_for_missing(store):
    await store.init()
    assert await store.get("amazon", 123) is None


async def test_get_returns_none_for_unknown_thread(store):
    await store.init()
    assert await store.get("amazon", 123, thread_id=42) is None


async def test_set_and_get_enabled(store):
    await store.init()
    await store.set("amazon", 123, None, True)
    assert await store.get("amazon", 123) is True


async def test_set_and_get_disabled(store):
    await store.init()
    await store.set("amazon", 123, None, False)
    assert await store.get("amazon", 123) is False


async def test_set_with_thread_id(store):
    await store.init()
    await store.set("amazon", 123, 42, True)
    assert await store.get("amazon", 123, 42) is True
    # Chat-wide (thread_id=None) should still be None
    assert await store.get("amazon", 123) is None


async def test_set_upserts(store):
    await store.init()
    await store.set("amazon", 123, None, True)
    await store.set("amazon", 123, None, False)
    assert await store.get("amazon", 123) is False


async def test_isolation_between_agents(store):
    await store.init()
    await store.set("amazon", 1, None, True)
    await store.set("other", 1, None, False)
    assert await store.get("amazon", 1) is True
    assert await store.get("other", 1) is False


async def test_isolation_between_chats(store):
    await store.init()
    await store.set("amazon", 1, None, True)
    await store.set("amazon", 2, None, False)
    assert await store.get("amazon", 1) is True
    assert await store.get("amazon", 2) is False


async def test_isolation_between_threads(store):
    await store.init()
    await store.set("amazon", 1, 10, True)
    await store.set("amazon", 1, 20, False)
    assert await store.get("amazon", 1, 10) is True
    assert await store.get("amazon", 1, 20) is False


async def test_clear_removes_entry(store):
    await store.init()
    await store.set("amazon", 1, None, True)
    await store.clear("amazon", 1)
    assert await store.get("amazon", 1) is None


async def test_clear_thread_leaves_chat_wide(store):
    await store.init()
    await store.set("amazon", 1, None, True)
    await store.set("amazon", 1, 42, False)
    await store.clear("amazon", 1, 42)
    assert await store.get("amazon", 1, 42) is None
    assert await store.get("amazon", 1) is True
