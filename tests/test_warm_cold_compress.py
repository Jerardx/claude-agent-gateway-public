from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from claude_agent.memory.cold import ColdMemory
from claude_agent.memory.compress import archive_cold, rotate_warm_to_cold, trim_hot_to_warm
from claude_agent.memory.hot import HotMemory
from claude_agent.memory.warm import WarmMemory


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


async def _make(workspace):
    hot = HotMemory(workspace)
    warm = WarmMemory(workspace)
    cold = ColdMemory(workspace)
    await hot.init()
    await warm.init()
    await cold.init()
    return hot, warm, cold


async def test_warm_append_and_format(workspace):
    _, warm, _ = await _make(workspace)
    entries = [
        {"ts": "2026-04-29T14:16:00+00:00", "source_tag": "own_voice",
         "user_text": "Расскажи про FBA", "agent_text": "FBA — Fulfillment by Amazon..."},
        {"ts": "2026-04-29T15:42:00+00:00", "source_tag": "own_text",
         "user_text": "Добавь в kb", "agent_text": "Добавлено в kb/fba/intro.md"},
    ]
    await warm.append_entries(entries)
    text = warm.path.read_text(encoding="utf-8")
    assert "## 2026-04-29" in text
    assert "[own_voice]" in text
    assert "[own_text]" in text
    assert "FBA" in text


async def test_warm_remove_older_than(workspace):
    _, warm, _ = await _make(workspace)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    old = (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%d")
    entries = [
        {"ts": f"{old}T10:00:00+00:00", "source_tag": "x", "user_text": "old", "agent_text": "old"},
        {"ts": f"{today}T10:00:00+00:00", "source_tag": "x", "user_text": "new", "agent_text": "new"},
    ]
    await warm.append_entries(entries)
    removed = await warm.remove_older_than_days(14)
    assert removed == 1
    text = warm.path.read_text(encoding="utf-8")
    assert old not in text
    assert today in text


async def test_trim_hot_to_warm_moves_old_rows(workspace):
    hot, warm, _ = await _make(workspace)
    # Insert one row directly with old ts
    import sqlite3
    conn = sqlite3.connect(hot.db_path)
    conn.execute("INSERT INTO hot_memory (chat_id, ts, source_tag, user_text, agent_text) VALUES (?, ?, ?, ?, ?)",
                 (1, (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(),
                  "own_text", "old user", "old agent"))
    conn.commit()
    conn.close()
    # And a fresh one
    await hot.append(chat_id=1, source_tag="own_text", user_text="new", agent_text="fresh")

    result = await trim_hot_to_warm(hot, warm, age_hours=24)
    assert result["moved"] == 1
    text = warm.path.read_text(encoding="utf-8")
    assert "old user" in text
    # The fresh row stays in HOT
    stats = await hot.stats()
    assert stats["count"] == 1


async def test_rotate_warm_to_cold(workspace):
    _, warm, cold = await _make(workspace)
    old_date = (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%d")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    entries = [
        {"ts": f"{old_date}T10:00:00+00:00", "source_tag": "x", "user_text": "ancient", "agent_text": "decision"},
        {"ts": f"{today}T10:00:00+00:00", "source_tag": "x", "user_text": "fresh", "agent_text": "today"},
    ]
    await warm.append_entries(entries)
    result = await rotate_warm_to_cold(warm, cold, age_days=14)
    assert result["moved"] == 1
    cold_text = cold.path.read_text(encoding="utf-8")
    assert "ancient" in cold_text
    assert "fresh" not in cold_text


async def test_archive_cold_when_large(workspace):
    _, _, cold = await _make(workspace)
    big_section = "## 2025-01-01\n" + ("- entry\n" * 1000)
    await cold.append_sections([big_section])
    result = await archive_cold(cold, threshold_bytes=1024)
    assert result["archived"] is not None
    assert "2025-01" not in cold.path.read_text(encoding="utf-8")  # cold reset


async def test_archive_cold_skip_when_small(workspace):
    _, _, cold = await _make(workspace)
    await cold.append_sections(["## 2025-01-01\n- tiny"])
    result = await archive_cold(cold, threshold_bytes=10000)
    assert result["archived"] is None
