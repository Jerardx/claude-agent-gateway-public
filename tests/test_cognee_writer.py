from __future__ import annotations

import pytest

from claude_agent.semantic.cognee_writer import CogneeWriter


@pytest.fixture
def writer_no_key(tmp_path):
    return CogneeWriter(
        storage_root=tmp_path / "cognee",
        llm_api_key="",
    )


@pytest.fixture
def writer_with_key(tmp_path):
    return CogneeWriter(
        storage_root=tmp_path / "cognee",
        llm_api_key="sk-test-dummy",
    )


# ---------------------------------------------------------------------------
# Disabled without LLM key
# ---------------------------------------------------------------------------

async def test_disabled_without_key(writer_no_key):
    await writer_no_key.init()
    assert writer_no_key.enabled is False


async def test_remember_noop_when_disabled(writer_no_key):
    await writer_no_key.init()
    # Should not raise
    await writer_no_key.remember(
        agent="a", chat_id=1, source_tag="own_text",
        user_text="hello", agent_text="world",
    )


async def test_recall_returns_empty_when_disabled(writer_no_key):
    await writer_no_key.init()
    result = await writer_no_key.recall(agent="a", chat_id=1, query="test")
    assert result == []


async def test_remember_note_returns_false_when_disabled(writer_no_key):
    await writer_no_key.init()
    ok = await writer_no_key.remember_note(
        agent="a", chat_id=1, thread_id=None, text="some note"
    )
    assert ok is False


async def test_remember_note_returns_false_for_empty_text(writer_no_key):
    await writer_no_key.init()
    ok = await writer_no_key.remember_note(
        agent="a", chat_id=1, thread_id=None, text="   "
    )
    assert ok is False


# ---------------------------------------------------------------------------
# _format static method (no cognee import needed)
# ---------------------------------------------------------------------------

def test_format_regular_tag():
    text = CogneeWriter._format("own_text", "hello", "world")
    assert text == "User: hello\nAgent: world"
    assert "[FORWARDED" not in text


def test_format_forwarded_tag():
    text = CogneeWriter._format("forwarded", "news item", "noted")
    assert "[FORWARDED CONTENT" in text
    assert "User: news item" in text
    assert "Agent: noted" in text


def test_format_voice_tag():
    text = CogneeWriter._format("own_voice", "spoken text", "reply")
    assert "User: spoken text" in text
    assert "[FORWARDED" not in text


# ---------------------------------------------------------------------------
# Skip tags
# ---------------------------------------------------------------------------

async def test_remember_skips_external_media_silently(writer_no_key):
    """external_media is in _SKIP_TAGS; must not raise even when disabled."""
    await writer_no_key.init()
    await writer_no_key.remember(
        agent="a", chat_id=1, source_tag="external_media",
        user_text="file.jpg", agent_text="ok",
    )


# ---------------------------------------------------------------------------
# With key: init creates storage dirs
# ---------------------------------------------------------------------------

async def test_init_creates_dirs_when_key_present(tmp_path):
    """Even if cognee is not installed, the dirs are created before the import."""
    root = tmp_path / "cog"
    w = CogneeWriter(storage_root=root, llm_api_key="sk-test-dummy")
    await w.init()
    # Dirs are created regardless of whether cognee import succeeds
    assert (root / "data_root").exists()
    assert (root / "system_root").exists()
    assert (root / "cache_root").exists()
    assert (root / "logs").exists()
