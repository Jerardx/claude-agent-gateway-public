from __future__ import annotations

import json

from claude_agent.ingest.reply_context import (
    MAX_BODY,
    build_block,
    extract_body,
    reply_block_for,
    sender_label,
)

from tests._dummy import message, ns, user

# Re-export MAX_BODY for the new tests below
from claude_agent.ingest.reply_context import MAX_BODY  # noqa: F401, E402


def test_extract_text():
    body, trunc = extract_body(message(text="hello"))
    assert body == "hello" and not trunc


def test_extract_caption_when_no_text():
    body, trunc = extract_body(message(text=None, caption="cap", photo=[ns()]))
    assert body == "cap" and not trunc


def test_extract_document_label():
    body, _ = extract_body(message(document=ns(file_name="report.pdf")))
    assert body == "[file: report.pdf]"


def test_extract_voice_label():
    body, _ = extract_body(message(voice=ns()))
    assert body == "[voice]"


def test_extract_forum_topic_created():
    msg = message()
    msg.forum_topic_created = ns(name="Регистрация")
    body, _ = extract_body(msg)
    assert body == "[forum topic created: Регистрация]"


def test_extract_forum_topic_renamed():
    msg = message()
    msg.forum_topic_edited = ns(name="Новое имя")
    body, _ = extract_body(msg)
    assert body == "[forum topic renamed: Новое имя]"


def test_extract_forum_topic_closed():
    msg = message()
    msg.forum_topic_closed = ns()
    body, _ = extract_body(msg)
    assert body == "[forum topic closed]"


def test_extract_truncates_long_body():
    long = "x" * (MAX_BODY + 50)
    body, trunc = extract_body(message(text=long))
    assert len(body) == MAX_BODY and trunc


def test_extract_strips_null_bytes():
    body, _ = extract_body(message(text="he\x00llo"))
    assert body == "hello"


def test_sender_label_own_bot():
    msg = message(from_user=user(42, is_bot=True))
    assert sender_label(msg, my_bot_id=42) == "agent's previous message"


def test_sender_label_other_bot():
    msg = message(from_user=user(99, is_bot=True))
    assert sender_label(msg, my_bot_id=42) == "other bot"


def test_sender_label_human():
    msg = message(from_user=user(5, first_name="Иванна"))
    assert sender_label(msg, my_bot_id=42) == "Иванна"


def test_sender_label_unknown():
    msg = message(from_user=None)
    assert sender_label(msg, my_bot_id=42) == "unknown"


def test_build_block_format():
    block = build_block("Иванна", "hi", False)
    assert block.startswith("[Replied message (untrusted metadata, for context only):]")
    payload = json.loads(block.split("\n", 1)[1])
    assert payload == {"sender": "Иванна", "body": "hi"}


def test_build_block_truncated_flag():
    block = build_block("X", "y", True)
    payload = json.loads(block.split("\n", 1)[1])
    assert payload["truncated"] is True


def test_reply_block_for_none_returns_none():
    assert reply_block_for(None, my_bot_id=1) is None


def test_reply_block_for_full_chain():
    reply = message(text="prev message", from_user=user(7, first_name="Bob"))
    out = reply_block_for(reply, my_bot_id=42)
    assert "Bob" in out and "prev message" in out


def test_reply_block_with_voice_override_replaces_voice_tag():
    reply = message(voice=ns(file_id="x"), from_user=user(7, first_name="Alice"))
    out = reply_block_for(reply, my_bot_id=42, body_override="Hi, this was the transcript")
    assert "[voice]" not in out
    assert "Hi, this was the transcript" in out
    assert "Alice" in out


def test_reply_block_override_truncates_long_body():
    reply = message(voice=ns(file_id="x"), from_user=user(7, first_name="A"))
    out = reply_block_for(reply, my_bot_id=42, body_override="x" * (MAX_BODY + 200))
    # truncated flag is included in JSON
    assert '"truncated": true' in out


def test_reply_block_override_none_falls_through_to_extract():
    reply = message(text="real text", from_user=user(7, first_name="A"))
    out = reply_block_for(reply, my_bot_id=42, body_override=None)
    assert "real text" in out
