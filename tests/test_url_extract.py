from __future__ import annotations

from claude_agent.ingest.url_extract import (
    build_links_block,
    extract_from_message,
    extract_urls,
)

from tests._dummy import entity, message


def test_no_entities():
    assert extract_urls("hi", None) == []
    assert extract_urls("hi", []) == []


def test_plain_url_entity():
    text = "see https://example.com here"
    ents = [entity("url", offset=4, length=19)]
    assert extract_urls(text, ents) == ["https://example.com"]


def test_text_link_entity():
    ents = [entity("text_link", url="https://hidden.example/page")]
    assert extract_urls("click here", ents) == ["https://hidden.example/page"]


def test_dedupe_preserves_order():
    text = "https://a.com and https://b.com and https://a.com"
    ents = [
        entity("url", offset=0, length=13),
        entity("url", offset=18, length=13),
        entity("url", offset=36, length=13),
    ]
    assert extract_urls(text, ents) == ["https://a.com", "https://b.com"]


def test_extract_from_message_combines_text_and_caption():
    msg = message(
        text="https://text.com",
        entities=[entity("url", offset=0, length=16)],
        caption="caption with https://cap.com",
        caption_entities=[entity("url", offset=13, length=15)],
    )
    urls = extract_from_message(msg)
    assert urls == ["https://text.com", "https://cap.com"]


def test_build_links_block_empty():
    assert build_links_block([]) is None


def test_build_links_block_format():
    block = build_links_block(["https://a", "https://b"])
    assert block == "[Links extracted from message:]\n- https://a\n- https://b"
