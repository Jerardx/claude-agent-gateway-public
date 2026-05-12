"""Extract hyperlinks from Telegram message entities.

Telegram delivers URLs in two entity types:
    type="url"        — plain URL written in the text; slice from text by offset/length
    type="text_link"  — masked link "[label](url)"; URL is in the entity's `url` attribute

Captioned media has the same structure under caption_entities.
"""
from __future__ import annotations


def extract_urls(text: str | None, entities) -> list[str]:
    """Return unique URLs preserving original order."""
    if not entities:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for ent in entities:
        ent_type = getattr(ent, "type", None)
        url: str | None = None
        if ent_type == "url" and text:
            offset = getattr(ent, "offset", 0)
            length = getattr(ent, "length", 0)
            url = text[offset:offset + length]
        elif ent_type == "text_link":
            url = getattr(ent, "url", None)
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def extract_from_message(msg) -> list[str]:
    text = getattr(msg, "text", None)
    text_entities = getattr(msg, "entities", None)
    caption = getattr(msg, "caption", None)
    caption_entities = getattr(msg, "caption_entities", None)

    urls = extract_urls(text, text_entities)
    for u in extract_urls(caption, caption_entities):
        if u not in urls:
            urls.append(u)
    return urls


def build_links_block(urls: list[str]) -> str | None:
    if not urls:
        return None
    lines = "\n".join(f"- {u}" for u in urls)
    return f"[Links extracted from message:]\n{lines}"
