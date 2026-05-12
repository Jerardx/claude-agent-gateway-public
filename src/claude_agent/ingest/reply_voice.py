"""Transcribe a voice/audio attachment in reply_to_message.

Used by processor.py to substitute the literal `[voice]` placeholder in the
reply-context block with the actual transcript when the user replies to a
voice message. Returns None if there's no voice attachment, no API key, or
transcription failed — caller falls back to `[voice]`.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from aiogram import Bot

from claude_agent.logging_setup import get_logger
from claude_agent.stt.elevenlabs import transcribe

log = get_logger("ingest.reply_voice")


async def transcribe_reply_voice(
    bot: Bot,
    reply_msg,
    *,
    elevenlabs_api_key: str,
    media_dir: Path,
) -> str | None:
    if reply_msg is None:
        log.info("reply_voice_skip", reason="reply_msg is None")
        return None

    voice = getattr(reply_msg, "voice", None)
    audio = getattr(reply_msg, "audio", None)
    media = voice or audio
    if media is None:
        log.info(
            "reply_voice_skip",
            reason="no voice or audio in reply_to",
            has_text=bool(getattr(reply_msg, "text", None)),
            has_caption=bool(getattr(reply_msg, "caption", None)),
        )
        return None

    if not elevenlabs_api_key:
        log.warning("reply_voice_skip", reason="elevenlabs_api_key empty")
        return None

    log.info(
        "reply_voice_attempt",
        kind="voice" if voice else "audio",
        file_id=getattr(media, "file_id", "?"),
        duration=getattr(media, "duration", None),
        size=getattr(media, "file_size", None),
        mime=getattr(media, "mime_type", None),
    )

    target = media_dir / f"reply-{uuid.uuid4().hex}_{media.file_unique_id}.ogg"
    try:
        file = await bot.get_file(media.file_id)
        if file.file_path is None:
            log.warning("reply_voice_no_file_path", file_id=media.file_id)
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        await bot.download_file(file.file_path, destination=target)
        log.info("reply_voice_downloaded", path=str(target), size=target.stat().st_size)
    except Exception as e:  # noqa: BLE001
        log.warning(
            "reply_voice_download_failed",
            error=str(e),
            error_type=type(e).__name__,
        )
        return None

    try:
        result = await transcribe(target, elevenlabs_api_key)
    except Exception as e:  # noqa: BLE001
        log.warning(
            "reply_voice_transcribe_failed",
            error=str(e),
            error_type=type(e).__name__,
        )
        result = None
    finally:
        try:
            target.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass

    if result is None:
        log.warning("reply_voice_transcribe_returned_none")
        return None
    transcript, lang = result
    log.info("reply_voice_transcribed", chars=len(transcript), language=lang)
    return transcript
