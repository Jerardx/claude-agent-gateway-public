"""WARM memory — markdown file inside agent workspace.

Receives entries trimmed from HOT (older than 24h). Stored as flat dated
sections so Claude can read the file as plain context via the ``Read``
tool on demand (not @-included).

File path: ``<workspace>/data/memory/warm.md``

Format (NEWEST first — date sections sorted descending, lines within each
section sorted by HH:MM descending). Claude reads top-down, so putting
fresh entries first means it sees the most relevant data first and can
stop early if it's enough::

    # WARM memory

    ## 2026-04-30
    - 16:05 [own_text] ...
    - 09:12 [own_voice] ...

    ## 2026-04-29
    - 15:42 [own_text] ...
    - 14:16 [own_voice] ...
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from claude_agent.logging_setup import get_logger

log = get_logger("memory.warm")

_HEADER = "# WARM memory\n\n_Rolling 14 days of trimmed conversation snippets. Newest entries first._\n\n"
_USER_SNIPPET = 80
_AGENT_SNIPPET = 140
# Pulls the "HH:MM" out of a WARM line like "- 14:16 [tag]: text".
# Unknown times sink to the bottom inside their date section.
_HHMM_RE = re.compile(r"^-\s+(\d{2}:\d{2})\b")


def _warm_line_hhmm(line: str) -> str:
    m = _HHMM_RE.match(line)
    return m.group(1) if m else "00:00"


def _shorten(s: str, limit: int) -> str:
    s = s.replace("\n", " ").replace("\x00", "").strip()
    if len(s) > limit:
        return s[:limit].rstrip() + "…"
    return s


def format_entry(ts_iso: str, source_tag: str, user_text: str, agent_text: str) -> str:
    hhmm = ts_iso[11:16] if len(ts_iso) >= 16 else "??:??"
    user = _shorten(user_text, _USER_SNIPPET)
    agent = _shorten(agent_text, _AGENT_SNIPPET)
    return f"- {hhmm} [{source_tag}] {user} → {agent}"


class WarmMemory:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)
        self.path = self.workspace / "data" / "memory" / "warm.md"
        self._lock = asyncio.Lock()

    async def init(self) -> None:
        await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(_HEADER, encoding="utf-8")

    async def append_entries(self, entries: list[dict]) -> None:
        """Append rows from HOT (each: {ts, source_tag, user_text, agent_text}).

        Each entry may additionally carry ``compressed_line`` — a ready WARM
        line produced by LLM summarisation. When present it is written
        as-is; otherwise we fall back to mechanical truncation via
        :func:`format_entry`. Mixed batches (some compressed, some not) are
        supported — e.g. when the LLM parser failed for a subset.

        Groups by date so each day gets one section.
        """
        if not entries:
            return
        async with self._lock:
            await asyncio.to_thread(self._append_sync, entries)

    def _append_sync(self, entries: list[dict]) -> None:
        # Pull existing bullet lines out, grouped by date, so we can merge
        # the new batch into the same date sections instead of appending a
        # duplicate "## YYYY-MM-DD" block.
        existing = self.path.read_text(encoding="utf-8") if self.path.exists() else _HEADER
        by_date: dict[str, list[str]] = {}
        for date, body in self._split_by_date(existing):
            for raw_line in body.split("\n"):
                line = raw_line.rstrip()
                if line.startswith("- "):
                    by_date.setdefault(date, []).append(line)

        for e in entries:
            ts = e.get("ts", "")
            date = ts[:10] if len(ts) >= 10 else "unknown"
            line = e.get("compressed_line")
            if not line:
                line = format_entry(
                    ts,
                    e.get("source_tag", "?"),
                    e.get("user_text", ""),
                    e.get("agent_text", ""),
                )
            by_date.setdefault(date, []).append(line)

        # Newest first: within each date sort by HH:MM descending, and emit
        # date sections themselves in descending date order.
        for date in by_date:
            by_date[date].sort(key=_warm_line_hhmm, reverse=True)

        out_lines: list[str] = [_HEADER.rstrip()]
        for date in sorted(by_date.keys(), reverse=True):
            out_lines.append("")
            out_lines.append(f"## {date}")
            out_lines.extend(by_date[date])
        self.path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    async def size_bytes(self) -> int:
        return await asyncio.to_thread(self._size_sync)

    def _size_sync(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0

    async def older_than_days(self, days: int) -> list[str]:
        """Return date-section blocks older than `days`. Each block is the
        full text starting at `## YYYY-MM-DD` up to the next `## ` header.
        """
        return await asyncio.to_thread(self._older_than_sync, days)

    def _older_than_sync(self, days: int) -> list[str]:
        if not self.path.exists():
            return []
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        text = self.path.read_text(encoding="utf-8")
        sections = self._split_by_date(text)
        return [body for date, body in sections if date < cutoff]

    async def remove_older_than_days(self, days: int) -> int:
        """Remove date sections older than `days`. Returns number of sections removed."""
        async with self._lock:
            return await asyncio.to_thread(self._remove_older_sync, days)

    def _remove_older_sync(self, days: int) -> int:
        if not self.path.exists():
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        text = self.path.read_text(encoding="utf-8")
        sections = self._split_by_date(text)
        kept = [(date, body) for date, body in sections if date >= cutoff]
        removed = len(sections) - len(kept)
        if removed == 0:
            return 0
        rebuilt = _HEADER + "\n".join(body for _, body in kept).strip() + "\n"
        self.path.write_text(rebuilt, encoding="utf-8")
        return removed

    @staticmethod
    def _split_by_date(text: str) -> list[tuple[str, str]]:
        """Split markdown by `## YYYY-MM-DD` headers. Returns [(date, section_text), ...]."""
        out: list[tuple[str, str]] = []
        cur_date: str | None = None
        cur_lines: list[str] = []
        for line in text.split("\n"):
            if line.startswith("## ") and len(line) >= 13 and line[3:13].count("-") == 2:
                if cur_date is not None:
                    out.append((cur_date, "\n".join(cur_lines).rstrip()))
                cur_date = line[3:13]
                cur_lines = [line]
            elif cur_date is not None:
                cur_lines.append(line)
        if cur_date is not None:
            out.append((cur_date, "\n".join(cur_lines).rstrip()))
        return out
