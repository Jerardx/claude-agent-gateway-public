"""ElevenLabs Scribe v2 transcription. Auto-detect language."""
from __future__ import annotations

import asyncio
from pathlib import Path

from elevenlabs.client import ElevenLabs

from claude_agent.logging_setup import get_logger

log = get_logger("stt.elevenlabs")

_SCRIBE_MODEL = "scribe_v2"


def _client(api_key: str) -> ElevenLabs:
    return ElevenLabs(api_key=api_key)


def _convert_sync(api_key: str, path: Path) -> tuple[str, str | None]:
    client = _client(api_key)
    with path.open("rb") as f:
        result = client.speech_to_text.convert(file=f, model_id=_SCRIBE_MODEL)
    text = getattr(result, "text", "") or ""
    lang = getattr(result, "language_code", None)
    return text.strip(), lang


async def transcribe(path: Path, api_key: str) -> tuple[str, str | None] | None:
    """Transcribe audio file via ElevenLabs Scribe v2.

    Returns (text, detected_language_code) on success, None on failure.
    """
    if not api_key:
        log.error("elevenlabs_api_key_missing")
        return None
    if not path.exists():
        log.error("audio_file_missing", path=str(path))
        return None

    try:
        text, lang = await asyncio.to_thread(_convert_sync, api_key, path)
    except Exception as e:  # noqa: BLE001
        log.exception("transcription_failed", error=str(e), path=str(path))
        return None

    if not text:
        log.warning("transcription_empty", path=str(path))
        return None

    log.info("transcribed", chars=len(text), language=lang, path=str(path))
    return text, lang
