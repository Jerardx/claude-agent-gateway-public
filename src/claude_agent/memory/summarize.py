"""LLM-based summarisation of HOT sections before they roll into WARM.

When HOT entries age out (>24h), we run them through `claude -p --model sonnet`
to produce one-line facts instead of mechanically truncating user/agent text
at 80/140 chars. The mechanical truncation is kept as a fallback when the CLI
is unavailable, fails, or returns garbage.

Design notes
------------
* The subprocess is spawned with ``cwd`` pointing to a **fresh temp directory**
  so the agent's `CLAUDE.md` (and its `@-include` of `hot.md`/`warm.md`) does
  NOT get loaded. That saves tens of thousands of tokens per compaction run
  and keeps the prompt focused on the raw sections we hand over.

* We pin the model to the agent-tier Sonnet (``claude-sonnet-4-6``) — the job
  is bulk text rewriting, not reasoning, and using the same model as the live
  agent would burn the rate limit pool.

* The output is parsed strictly: each section must come back as
  ``N. HH:MM [tag]: <fact>``. If any line fails to parse, we return ``None``
  for that index and the caller falls back to the mechanical line for that
  one section only — partial failure does not poison the whole batch.

Public API
----------
* :func:`summarize_hot_sections` — async entry point used by
  :func:`claude_agent.memory.compress.trim_hot_to_warm`.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
from pathlib import Path

from claude_agent.logging_setup import get_logger

log = get_logger("memory.summarize")

# Model used for summarisation. Hard-coded on purpose: this job is text
# rewriting, not reasoning, and we don't want it to swing with per-agent
# model overrides.
_MODEL = "claude-sonnet-4-6"

# Subprocess hard cap. Sonnet on ~100 short entries finishes well under this;
# the timeout is mostly a safety-net against the CLI hanging on auth issues.
_TIMEOUT_SEC = 120

# Per-output-line parser: "  1. 14:16 [own_voice]: Fixed Cloudflare blocking"
_LINE_RE = re.compile(
    r"^\s*(?P<n>\d+)[.)]\s+"
    r"(?P<hhmm>\d{2}:\d{2})\s+"
    r"\[(?P<tag>[A-Za-z0-9_\-]+)\]\s*[:\-—]\s*"
    r"(?P<fact>.+?)\s*$"
)


def _format_section_for_prompt(idx: int, section: dict) -> str:
    """Render one HOT section in the input block we hand to Sonnet."""
    ts_iso = section.get("ts_iso", "")
    hhmm = ts_iso[11:16] if len(ts_iso) >= 16 else "??:??"
    tag = section.get("source_tag") or "?"
    user = (section.get("user_text") or "").strip()
    agent = (section.get("agent_text") or "").strip()
    # Keep raw bodies — the whole point of LLM compaction is that it can see
    # the full exchange before summarising.
    return (
        f"### Запись {idx}. [{hhmm}] [{tag}]\n"
        f"USER:\n{user}\n\n"
        f"AGENT:\n{agent}"
    )


def _build_prompt(sections: list[dict]) -> str:
    blocks = [
        _format_section_for_prompt(i + 1, s) for i, s in enumerate(sections)
    ]
    joined = "\n\n---\n\n".join(blocks)
    n = len(sections)
    return (
        f"Сожми каждую из {n} записей ниже в ОДНУ строку — суть, ключевые факты, "
        f"числа, имена, ссылки, решения. Без воды и вводных оборотов.\n\n"
        f"Формат каждой выходной строки СТРОГО:\n"
        f"  N. HH:MM [tag]: <факт одной фразой>\n\n"
        f"Где:\n"
        f"- N — порядковый номер записи (1..{n}), совпадает со входом\n"
        f"- HH:MM — время записи\n"
        f"- tag — source_tag в квадратных скобках (как во входе)\n"
        f"- <факт> — на том же языке что оригинал, без markdown, без переносов\n\n"
        f"Правила:\n"
        f"- Ровно {n} строк на выходе, каждая начинается с номера\n"
        f"- Ничего лишнего: ни заголовков, ни нумерованных списков-маркеров, "
        f"ни блоков кода\n"
        f"- Если запись бессмысленная (тест/случайный шум) — всё равно дай строку "
        f"вида `N. HH:MM [tag]: тест связи` или подобную короткую\n\n"
        f"Записи:\n\n{joined}"
    )


def _parse_output(raw: str, expected_count: int) -> list[str | None]:
    """Parse Sonnet's response into a list of compressed lines.

    Returns a list of length ``expected_count``. Slots that could not be
    parsed are ``None`` so the caller can fall back per-entry.
    """
    out: list[str | None] = [None] * expected_count
    for line in raw.splitlines():
        m = _LINE_RE.match(line)
        if not m:
            continue
        try:
            n = int(m.group("n"))
        except ValueError:
            continue
        idx = n - 1
        if 0 <= idx < expected_count and out[idx] is None:
            # Re-emit in the canonical WARM line format.
            out[idx] = (
                f"- {m.group('hhmm')} [{m.group('tag')}]: "
                f"{m.group('fact').strip()}"
            )
    return out


async def _run_claude(prompt: str) -> str | None:
    """Spawn `claude -p` from a clean temp dir. Returns stdout text or None.

    The temp dir is the key trick: it prevents Claude Code from auto-loading
    the agent's CLAUDE.md (which itself @-includes hot.md/warm.md). That
    saves both tokens and a recursion risk (compressing HOT while HOT is in
    the prompt would be a footgun).

    The prompt is fed via **stdin**, not as a CLI argument. Windows'
    CreateProcess caps the whole command line at ~32K chars (UNICODE_STRING_MAX),
    and a batch of 30+ HOT sections at snippet_chars=2000 easily blows past
    that with ``WinError 206``. Stdin has no such limit on any platform.
    """
    claude_bin = shutil.which("claude")
    if not claude_bin:
        log.warning("claude_cli_not_found")
        return None

    tmpdir = Path(tempfile.mkdtemp(prefix="cc-summarize-"))
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                claude_bin,
                "-p",
                "--model",
                _MODEL,
                "--output-format",
                "text",
                "--permission-mode",
                "default",
                cwd=str(tmpdir),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (OSError, FileNotFoundError) as exc:
            log.warning("claude_spawn_failed", error=str(exc))
            return None

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=prompt.encode("utf-8")),
                timeout=_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            log.warning("claude_timeout", timeout_sec=_TIMEOUT_SEC)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            return None

        if proc.returncode != 0:
            log.warning(
                "claude_nonzero_exit",
                code=proc.returncode,
                stderr=(stderr.decode(errors="replace")[:300] if stderr else ""),
            )
            return None
        return stdout.decode(errors="replace")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def summarize_hot_sections(sections: list[dict]) -> list[str | None] | None:
    """Compress HOT sections into one-liners via Claude Sonnet.

    Returns a list of length ``len(sections)`` where each element is either:
      - a ready WARM line ``"- HH:MM [tag]: <fact>"`` (LLM succeeded for that
        section), or
      - ``None`` (LLM failed for that one — caller should fall back to the
        mechanical truncation for this entry only).

    Returns the *outer* ``None`` only when the LLM call as a whole could not
    run (CLI missing, timeout, non-zero exit). In that case the caller treats
    the whole batch as un-summarised.
    """
    if not sections:
        return []

    prompt = _build_prompt(sections)
    raw = await _run_claude(prompt)
    if raw is None:
        return None

    parsed = _parse_output(raw, len(sections))
    matched = sum(1 for x in parsed if x is not None)
    log.info(
        "summarize_done",
        input_sections=len(sections),
        parsed_lines=matched,
        miss=len(sections) - matched,
    )
    return parsed
