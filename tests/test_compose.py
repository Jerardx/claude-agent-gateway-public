from __future__ import annotations

from types import SimpleNamespace

from claude_agent.ingest.compose import attachments_block, compose_prompt, topic_block_for


def test_text_only():
    assert compose_prompt(user_text="hello") == "hello"


def test_full_stack_order():
    out = compose_prompt(
        user_text="please summarize",
        topic_block="[Forum topic: thread_id=42, chat_id=-100123]",
        forward_prefix="[Forwarded from: Alice]",
        links_block="[Links extracted from message:]\n- https://a",
        reply_block="[Replied message (untrusted metadata, for context only):]\n{}",
    )
    lines = out.split("\n\n")
    assert lines[0].startswith("[Forum topic:")
    assert lines[1] == "[Forwarded from: Alice]"
    assert lines[2].startswith("[Links extracted")
    assert lines[3].startswith("[Replied message")
    assert lines[4] == "please summarize"


def test_only_some_blocks():
    out = compose_prompt(
        user_text="hi",
        forward_prefix="[Forwarded from: X]",
    )
    assert out == "[Forwarded from: X]\n\nhi"


def test_topic_block_returns_none_for_non_topic():
    msg = SimpleNamespace(is_topic_message=False, message_thread_id=42, chat=SimpleNamespace(id=-100))
    assert topic_block_for(msg) is None


def test_topic_block_id_only():
    msg = SimpleNamespace(
        is_topic_message=True,
        message_thread_id=42,
        chat=SimpleNamespace(id=-100123),
        forum_topic_created=None,
    )
    block = topic_block_for(msg)
    assert "thread_id=42" in block
    assert "chat_id=-100123" in block
    assert "name=" not in block


def test_topic_block_with_name_on_creation_event():
    created = SimpleNamespace(name="Регистрация Amazon")
    msg = SimpleNamespace(
        is_topic_message=True,
        message_thread_id=99,
        chat=SimpleNamespace(id=-100456),
        forum_topic_created=created,
    )
    block = topic_block_for(msg)
    assert "thread_id=99" in block
    assert "name='Регистрация Amazon'" in block


def test_attachments_block_empty():
    assert attachments_block([]) is None


def test_attachments_block_single_with_meta():
    block = attachments_block([
        {"path": "/ws/inbox/x.zip", "name": "x.zip", "mime": "application/zip", "size_bytes": 12345}
    ])
    assert "[Attached files" in block
    assert "/ws/inbox/x.zip" in block
    assert "name='x.zip'" in block
    assert "mime=application/zip" in block
    assert "size=12345" in block


def test_attachments_block_multiple():
    block = attachments_block([
        {"path": "/p/a.md", "name": "a.md", "mime": "text/markdown", "size_bytes": 100},
        {"path": "/p/b.py"},
    ])
    lines = block.splitlines()
    assert len(lines) == 3  # header + 2 entries
    assert "/p/a.md" in lines[1]
    assert "/p/b.py" in lines[2]


def test_compose_includes_attachments_block():
    out = compose_prompt(
        user_text="разбери",
        attachments_block="[Attached files (saved by gateway, ready for Read/Bash):]\n- /ws/inbox/x.zip",
    )
    assert "[Attached files" in out
    assert out.endswith("разбери")
