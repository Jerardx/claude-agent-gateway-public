from __future__ import annotations

from claude_agent.ingest.classify import classify_message, classify_source

from tests._dummy import message, ns


def test_own_text_default():
    assert classify_source(
        is_forwarded=False, has_voice=False, has_audio=False, has_external_media=False
    ) == "own_text"


def test_voice_takes_precedence_over_media():
    assert classify_source(
        is_forwarded=False, has_voice=True, has_audio=False, has_external_media=True
    ) == "own_voice"


def test_forwarded_overrides_everything():
    assert classify_source(
        is_forwarded=True, has_voice=True, has_audio=False, has_external_media=True
    ) == "forwarded"


def test_external_media_when_no_voice_no_forward():
    assert classify_source(
        is_forwarded=False, has_voice=False, has_audio=False, has_external_media=True
    ) == "external_media"


def test_classify_message_text_only():
    assert classify_message(message(text="hi")) == "own_text"


def test_classify_message_voice():
    assert classify_message(message(voice=ns(file_id="x"))) == "own_voice"


def test_classify_message_forwarded_text():
    fwd = ns(sender_user=ns(full_name="Alice"))
    assert classify_message(message(text="hi", forward_origin=fwd)) == "forwarded"


def test_classify_message_photo():
    assert classify_message(message(photo=[ns(file_id="x")])) == "external_media"
