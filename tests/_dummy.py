"""Tiny stand-ins for aiogram message objects, used in unit tests."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def ns(**kwargs: Any) -> SimpleNamespace:
    return SimpleNamespace(**kwargs)


def user(uid: int, first_name: str = "User", is_bot: bool = False, **extra: Any) -> SimpleNamespace:
    return ns(id=uid, first_name=first_name, is_bot=is_bot, **extra)


def message(
    *,
    text: str | None = None,
    caption: str | None = None,
    voice: Any = None,
    audio: Any = None,
    photo: Any = None,
    video: Any = None,
    document: Any = None,
    sticker: Any = None,
    forward_origin: Any = None,
    reply_to_message: Any = None,
    entities: list | None = None,
    caption_entities: list | None = None,
    from_user: Any = None,
) -> SimpleNamespace:
    return ns(
        text=text,
        caption=caption,
        voice=voice,
        audio=audio,
        photo=photo,
        video=video,
        video_note=None,
        document=document,
        sticker=sticker,
        animation=None,
        forward_origin=forward_origin,
        reply_to_message=reply_to_message,
        entities=entities,
        caption_entities=caption_entities,
        from_user=from_user,
    )


def entity(type: str, offset: int = 0, length: int = 0, url: str | None = None) -> SimpleNamespace:
    return ns(type=type, offset=offset, length=length, url=url)
