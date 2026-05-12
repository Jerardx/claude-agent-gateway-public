from __future__ import annotations

import asyncio
import time

import pytest

from claude_agent.memory.hot import HotMemory


@pytest.fixture
def hot(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return HotMemory(workspace)


async def test_init_creates_db(hot):
    await hot.init()
    assert hot.db_path.exists()


async def test_append_and_recent(hot):
    await hot.init()
    await hot.append(chat_id=42, source_tag="own_text", user_text="hi", agent_text="hello")
    await hot.append(chat_id=42, source_tag="own_voice", user_text="ok", agent_text="alright")
    rows = await hot.recent(42, limit=10)
    assert len(rows) == 2
    assert rows[0]["user_text"] == "ok"
    assert rows[1]["source_tag"] == "own_text"


async def test_truncates_long_text(hot):
    await hot.init()
    await hot.append(chat_id=1, source_tag="own_text", user_text="x" * 5000, agent_text="y" * 5000)
    rows = await hot.recent(1)
    assert len(rows[0]["user_text"]) <= 700  # 600 chars + ellipsis padding


async def test_isolation_between_chats(hot):
    await hot.init()
    await hot.append(chat_id=1, source_tag="t", user_text="a", agent_text="b")
    await hot.append(chat_id=2, source_tag="t", user_text="c", agent_text="d")
    assert len(await hot.recent(1)) == 1
    assert len(await hot.recent(2)) == 1


async def test_stats(hot):
    await hot.init()
    await hot.append(chat_id=1, source_tag="t", user_text="x", agent_text="y")
    s = await hot.stats()
    assert s["count"] == 1
    assert s["oldest"] == s["newest"]


async def test_delete_older_than(hot):
    await hot.init()
    await hot.append(chat_id=1, source_tag="t", user_text="a", agent_text="b")
    deleted = await hot.delete_older_than(hours=24)
    assert deleted == 0
    deleted = await hot.delete_older_than(hours=0)
    assert deleted == 1
    assert (await hot.stats())["count"] == 0


async def test_concurrent_appends(hot):
    await hot.init()

    async def add(i):
        await hot.append(chat_id=99, source_tag="t", user_text=f"u{i}", agent_text=f"a{i}")

    await asyncio.gather(*[add(i) for i in range(20)])
    assert (await hot.stats())["count"] == 20
