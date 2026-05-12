from __future__ import annotations

import pytest

from claude_agent.runner.cognee_subscriptions import CogneeSubscriptionStore
from claude_agent.semantic.policy import should_remember


@pytest.fixture
async def subs(tmp_path):
    store = CogneeSubscriptionStore(tmp_path / "gateway.db")
    await store.init()
    return store


class _Cfg:
    """Minimal AgentConfig stand-in."""

    def __init__(self, *, default=False, chats=None, topics=None):
        self.cognee_enabled_default = default
        self.cognee_allow_chats: list[int] = chats or []
        self.cognee_allow_topics: dict[str, list[int]] = topics or {}


# ---------------------------------------------------------------------------
# 4. Default fallback
# ---------------------------------------------------------------------------

async def test_default_false(subs):
    cfg = _Cfg(default=False)
    allowed, reason = await should_remember(
        agent="a", chat_id=1, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert not allowed
    assert "default" in reason


async def test_default_true(subs):
    cfg = _Cfg(default=True)
    allowed, reason = await should_remember(
        agent="a", chat_id=1, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert allowed
    assert "default" in reason


# ---------------------------------------------------------------------------
# 3. Config: allow_chats
# ---------------------------------------------------------------------------

async def test_allow_chats_match(subs):
    cfg = _Cfg(chats=[42])
    allowed, reason = await should_remember(
        agent="a", chat_id=42, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert allowed
    assert "allow_chats" in reason


async def test_allow_chats_no_match(subs):
    cfg = _Cfg(chats=[99])
    allowed, reason = await should_remember(
        agent="a", chat_id=42, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert not allowed


# ---------------------------------------------------------------------------
# 2. Config: allow_topics
# ---------------------------------------------------------------------------

async def test_allow_topics_match(subs):
    cfg = _Cfg(topics={"42": [2]})
    allowed, reason = await should_remember(
        agent="a", chat_id=42, thread_id=2, cfg=cfg, subscriptions=subs
    )
    assert allowed
    assert "allow_topics" in reason


async def test_allow_topics_wrong_thread(subs):
    cfg = _Cfg(topics={"42": [2]})
    allowed, reason = await should_remember(
        agent="a", chat_id=42, thread_id=99, cfg=cfg, subscriptions=subs
    )
    assert not allowed


async def test_allow_topics_no_thread_skips_topics(subs):
    """No thread_id → topic whitelist is not consulted."""
    cfg = _Cfg(topics={"42": [2]})
    allowed, reason = await should_remember(
        agent="a", chat_id=42, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert not allowed  # falls through to default (False)


# ---------------------------------------------------------------------------
# 1b. Chat-wide dynamic override
# ---------------------------------------------------------------------------

async def test_chat_override_on_beats_default_off(subs):
    await subs.set("a", 1, None, True)
    cfg = _Cfg(default=False)
    allowed, reason = await should_remember(
        agent="a", chat_id=1, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert allowed
    assert "override on chat" in reason


async def test_chat_override_off_beats_default_on(subs):
    await subs.set("a", 1, None, False)
    cfg = _Cfg(default=True)
    allowed, reason = await should_remember(
        agent="a", chat_id=1, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert not allowed


# ---------------------------------------------------------------------------
# 1a. Topic-specific dynamic override (highest priority)
# ---------------------------------------------------------------------------

async def test_topic_override_on_beats_chat_override_off(subs):
    await subs.set("a", 1, None, False)   # chat-wide: off
    await subs.set("a", 1, 7, True)       # topic 7: on
    cfg = _Cfg(default=False)
    allowed, reason = await should_remember(
        agent="a", chat_id=1, thread_id=7, cfg=cfg, subscriptions=subs
    )
    assert allowed
    assert "topic 7" in reason


async def test_topic_override_off_beats_config_allow_topics(subs):
    await subs.set("a", 1, 7, False)   # dynamic off for topic 7
    cfg = _Cfg(topics={"1": [7]})       # config says topic 7 is allowed
    allowed, reason = await should_remember(
        agent="a", chat_id=1, thread_id=7, cfg=cfg, subscriptions=subs
    )
    assert not allowed
    assert "topic 7" in reason


async def test_different_chat_isolation(subs):
    """Override for chat 1 must not affect chat 2."""
    await subs.set("a", 1, None, True)
    cfg = _Cfg(default=False)
    allowed, _ = await should_remember(
        agent="a", chat_id=2, thread_id=None, cfg=cfg, subscriptions=subs
    )
    assert not allowed
