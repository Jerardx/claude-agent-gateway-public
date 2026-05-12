from __future__ import annotations

from claude_agent.ingest.forward import forward_prefix

from tests._dummy import ns


def test_no_origin_returns_none():
    assert forward_prefix(None) is None


def test_user_with_full_name():
    origin = ns(sender_user=ns(full_name="Иванна Петрова"))
    assert forward_prefix(origin) == "[Forwarded from: Иванна Петрова]"


def test_user_with_first_last_only():
    origin = ns(sender_user=ns(full_name=None, first_name="Иванна", last_name="П"))
    assert forward_prefix(origin) == "[Forwarded from: Иванна П]"


def test_hidden_user():
    origin = ns(sender_user_name="Hidden User")
    assert forward_prefix(origin) == "[Forwarded from: Hidden User]"


def test_channel():
    origin = ns(chat=ns(title="My Channel"))
    assert forward_prefix(origin) == "[Forwarded from: My Channel]"


def test_anonymous_chat():
    origin = ns(sender_chat=ns(title="Anon Group"))
    assert forward_prefix(origin) == "[Forwarded from: Anon Group]"


def test_unknown_origin():
    origin = ns(weird_field=123)
    assert forward_prefix(origin) == "[Forwarded from: unknown]"
