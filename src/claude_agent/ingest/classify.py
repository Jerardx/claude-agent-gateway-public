"""Classify the source of an incoming message into one of four buckets.

Output drives downstream routing:
    own_text       — operator typed text directly
    own_voice      — operator sent a voice/audio message (will be transcribed)
    forwarded      — message forwarded from someone else
    external_media — photo/video/document/sticker (not from operator's own writing)

Distinct from media presence: a forwarded text message is `forwarded`, not
`own_text`. A photo with a caption from the operator's keyboard is still
`external_media` because the underlying content originated outside.
"""
from __future__ import annotations


def classify_source(
    *,
    is_forwarded: bool,
    has_voice: bool,
    has_audio: bool,
    has_external_media: bool,
) -> str:
    if is_forwarded:
        return "forwarded"
    if has_voice or has_audio:
        return "own_voice"
    if has_external_media:
        return "external_media"
    return "own_text"


def classify_message(msg) -> str:
    is_fwd = getattr(msg, "forward_origin", None) is not None
    has_voice = getattr(msg, "voice", None) is not None
    has_audio = getattr(msg, "audio", None) is not None
    has_external = any(
        getattr(msg, attr, None) is not None
        for attr in ("photo", "video", "video_note", "document", "sticker", "animation")
    )
    return classify_source(
        is_forwarded=is_fwd,
        has_voice=has_voice,
        has_audio=has_audio,
        has_external_media=has_external,
    )
