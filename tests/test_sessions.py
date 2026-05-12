from __future__ import annotations

import pytest

from claude_agent.runner.sessions import SessionStore


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path / "gateway.db")


async def test_init_creates_db(store):
    await store.init()
    assert store.db_path.exists()


async def test_get_returns_none_for_missing(store):
    await store.init()
    assert await store.get("amazon", 1) is None


async def test_save_and_get(store):
    await store.init()
    await store.save("amazon", 1, "sid-abc")
    assert await store.get("amazon", 1) == "sid-abc"


async def test_save_upserts(store):
    await store.init()
    await store.save("amazon", 1, "sid-1")
    await store.save("amazon", 1, "sid-2")
    assert await store.get("amazon", 1) == "sid-2"


async def test_isolation_between_agents(store):
    await store.init()
    await store.save("amazon", 1, "sid-a")
    await store.save("kaelthas", 1, "sid-k")
    assert await store.get("amazon", 1) == "sid-a"
    assert await store.get("kaelthas", 1) == "sid-k"


async def test_isolation_between_chats(store):
    await store.init()
    await store.save("amazon", 1, "sid-1")
    await store.save("amazon", 2, "sid-2")
    assert await store.get("amazon", 1) == "sid-1"
    assert await store.get("amazon", 2) == "sid-2"


async def test_clear(store):
    await store.init()
    await store.save("amazon", 1, "sid-1")
    await store.clear("amazon", 1)
    assert await store.get("amazon", 1) is None
