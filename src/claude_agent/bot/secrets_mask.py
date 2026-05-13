"""Mask secret-looking substrings before they hit Telegram.

Live-progress carousels (``ProgressDisplay``, ``DraftStreamer``) re-broadcast
whatever the agent says into the chat. If the agent runs e.g.
``Bash curl -H "Authorization: Bearer sk_aa2bcb…"``, the placeholder edit
contains that token verbatim — visible to everyone in the chat. In a group
this is a real leak.

Patterns covered are the ones that actually show up in our pipeline:

* IPv4 addresses (rare in legit progress text — usually log fragments)
* Telegram bot tokens (``digits:AA…``)
* OpenAI / Anthropic-style ``sk_…`` keys (32+ chars)
* Generic high-entropy alphanumeric runs (~30+ chars, GitHub/Stripe/etc.)
* Supabase project subdomains (``<id>.supabase.co``)
* Bearer / Basic auth lines from HTTP request snippets

This is a best-effort masker, not a security boundary — the agent should
still avoid logging secrets at all. The goal is to plug the obvious leak
when a model genuinely doesn't know which token it just typed.
"""
from __future__ import annotations

import re

# Pre-compiled patterns. Ordered: more specific first so generic high-entropy
# rule doesn't eat a bot token.

_IPV4 = re.compile(
    r"\b(?P<a>\d{1,3})\.(?P<b>\d{1,3})\.(?P<c>\d{1,3})\.(?P<d>\d{1,3})\b"
)

# Telegram bot token: <numeric>:<32+ alnum/dash/underscore>
_BOT_TOKEN = re.compile(r"\b(\d{6,12}):(AA[A-Za-z0-9_-]{30,})\b")

# Anthropic / OpenAI / Stripe-style explicit prefixes
_PREFIXED_KEY = re.compile(
    r"\b(sk[-_](?:ant|live|test|proj)[-_][A-Za-z0-9_-]{20,}|"
    r"xox[bp]-[A-Za-z0-9-]{20,}|"
    r"ghp_[A-Za-z0-9]{30,}|gho_[A-Za-z0-9]{30,}|"
    r"AIza[A-Za-z0-9_-]{30,})\b"
)

# Generic 30+ char alnum runs — covers most opaque tokens. Anchored to
# word boundaries to avoid eating ordinary identifiers. The minimum length
# is deliberately high to skip session ids (we DO want those visible).
_GENERIC_TOKEN = re.compile(r"\b([A-Za-z0-9][A-Za-z0-9_-]{34,})\b")

_SUPABASE_HOST = re.compile(r"\b([a-z0-9]{10,})\.supabase\.co\b")

# `Authorization: Bearer …` and `Authorization: Basic …` — keep the scheme
# visible, redact the credential.
_AUTH_HEADER = re.compile(
    r"(Authorization:\s*(?:Bearer|Basic)\s+)([A-Za-z0-9._-]{8,})",
    re.IGNORECASE,
)


def _mask_ipv4(m: re.Match) -> str:
    # Keep first and last octet so debug still hints at the network range.
    return f"{m.group('a')}.***.***.{m.group('d')}"


def _mask_bot_token(m: re.Match) -> str:
    prefix, suffix = m.group(1), m.group(2)
    # 123456789:AA*****abc  — enough left for the operator to recognise which
    # bot it was, opaque enough to be useless if pasted.
    return f"{prefix[:3]}***:{suffix[:2]}***{suffix[-3:]}"


def _mask_token(m: re.Match) -> str:
    s = m.group(1)
    return f"{s[:4]}***{s[-4:]}" if len(s) > 12 else "***"


def _mask_supabase(m: re.Match) -> str:
    s = m.group(1)
    return f"{s[:4]}***{s[-3:]}.supabase.co"


def _mask_auth(m: re.Match) -> str:
    return m.group(1) + "***"


def mask(text: str) -> str:
    """Return ``text`` with likely secrets replaced by short opaque markers.

    Idempotent and side-effect free. Whitespace and structure are preserved
    so the progress carousel still reads naturally.
    """
    if not text:
        return text
    text = _AUTH_HEADER.sub(_mask_auth, text)
    text = _BOT_TOKEN.sub(_mask_bot_token, text)
    text = _PREFIXED_KEY.sub(_mask_token, text)
    text = _SUPABASE_HOST.sub(_mask_supabase, text)
    text = _IPV4.sub(_mask_ipv4, text)
    text = _GENERIC_TOKEN.sub(_mask_token, text)
    return text


__all__ = ["mask"]
