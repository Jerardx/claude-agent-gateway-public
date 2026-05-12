"""HOT memory — rolling recent-conversation log, plain markdown.

Each turn appends a new section to `<workspace>/data/memory/hot.md`. The file
is intentionally markdown so it can be referenced from CLAUDE.md via the
native Claude Code `@include` directive — that's how Claude actually gets the
recent context on every turn. SQLite was used historically but couldn't be
loaded via @include, so the memory layer was effectively dead.

Section format (one per turn, separated by `---`):

    ## 2026-05-11T16:30:15Z | chat=-1001234567890 | own_text
    **User:** ...

    **Agent:** ...

    ---

`trim_hot_to_warm` parses sections by timestamp and moves stale ones to
warm.md. We keep parsing fast and forgiving: malformed sections are skipped,
never raise.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from claude_agent.logging_setup import get_logger

log = get_logger("memory.hot")

_DEFAULT_SNIPPET = 2000  # default max chars per side (overridable per-agent)
_HEADER_PREAMBLE = (
    "# HOT memory\n\n"
    "Rolling recent-conversation window. Newest entries at the bottom. "
    "Sections older than 24h are rotated into WARM by `trim_hot_to_warm`.\n\n"
)
# Match a section header like:
#   ## 2026-05-11T16:30:15Z | chat=-1001234567890 | own_text
_HEADER_RE = re.compile(
    r"^## (?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| chat=(?P<chat>-?\d+) \| (?P<tag>\S+)\s*$",
    re.MULTILINE,
)


def _truncate(s: str, limit: int) -> str:
    s = (s or "").replace("\x00", "").strip()
    return s if len(s) <= limit else s[:limit] + "…"


def _format_section(
    *,
    ts: datetime,
    chat_id: int,
    source_tag: str,
    user_text: str,
    agent_text: str,
    snippet_chars: int,
) -> str:
    """Render a single HOT entry. Must round-trip with `_parse_sections`."""
    header = (
        f"## {ts.strftime('%Y-%m-%dT%H:%M:%SZ')} "
        f"| chat={chat_id} | {source_tag}"
    )
    return (
        f"{header}\n"
        f"**User:** {_truncate(user_text, snippet_chars)}\n\n"
        f"**Agent:** {_truncate(agent_text, snippet_chars)}\n\n"
        f"---\n\n"
    )


class HotMemory:
    def __init__(
        self,
        workspace: Path,
        *,
        snippet_chars: int = _DEFAULT_SNIPPET,
    ) -> None:
        self.workspace = Path(workspace)
        self.path = self.workspace / "data" / "memory" / "hot.md"
        self.snippet_chars = max(100, int(snippet_chars))
        self._lock = asyncio.Lock()

    # Kept for backward-compat with callers that referenced .db_path.
    @property
    def db_path(self) -> Path:  # pragma: no cover - legacy alias
        return self.path

    async def init(self) -> None:
        await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(_HEADER_PREAMBLE, encoding="utf-8")

    async def append(
        self,
        chat_id: int,
        source_tag: str,
        user_text: str,
        agent_text: str,
    ) -> None:
        async with self._lock:
            await asyncio.to_thread(
                self._append_sync, chat_id, source_tag, user_text, agent_text
            )

    def _append_sync(
        self,
        chat_id: int,
        source_tag: str,
        user_text: str,
        agent_text: str,
    ) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(_HEADER_PREAMBLE, encoding="utf-8")
        section = _format_section(
            ts=datetime.now(timezone.utc),
            chat_id=chat_id,
            source_tag=source_tag,
            user_text=user_text,
            agent_text=agent_text,
            snippet_chars=self.snippet_chars,
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(section)

    async def stats(self) -> dict:
        return await asyncio.to_thread(self._stats_sync)

    def _stats_sync(self) -> dict:
        if not self.path.exists():
            return {"count": 0, "oldest": None, "newest": None, "size_bytes": 0}
        sections = self._read_sections_sync()
        oldest = sections[0]["ts_iso"] if sections else None
        newest = sections[-1]["ts_iso"] if sections else None
        return {
            "count": len(sections),
            "oldest": oldest,
            "newest": newest,
            "size_bytes": self.path.stat().st_size,
        }

    async def recent(self, chat_id: int, limit: int = 20) -> list[dict]:
        """Return the last `limit` sections for this chat (newest first)."""
        return await asyncio.to_thread(self._recent_sync, chat_id, limit)

    def _recent_sync(self, chat_id: int, limit: int) -> list[dict]:
        sections = self._read_sections_sync()
        relevant = [s for s in sections if s["chat_id"] == chat_id]
        # newest first
        return list(reversed(relevant[-limit:]))

    async def delete_older_than(self, hours: int = 24) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._delete_older_sync, hours)

    def _delete_older_sync(self, hours: int) -> int:
        if not self.path.exists():
            return 0
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        sections = self._read_sections_sync()
        kept = [s for s in sections if s["ts"] >= cutoff]
        deleted = len(sections) - len(kept)
        if deleted > 0:
            self._rewrite_sync(kept)
        return deleted

    async def read_older_than(self, hours: int = 24) -> list[dict]:
        """Return raw section dicts older than the cutoff (no mutation)."""
        return await asyncio.to_thread(self._read_older_sync, hours)

    def _read_older_sync(self, hours: int) -> list[dict]:
        if not self.path.exists():
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        return [s for s in self._read_sections_sync() if s["ts"] < cutoff]

    # ── Internals ───────────────────────────────────────────────────────────

    def _read_sections_sync(self) -> list[dict]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8")
        # Strip preamble: parse from first '## ' header onward.
        sections: list[dict] = []
        for match in _HEADER_RE.finditer(raw):
            header_end = match.end()
            # body spans until next '## ' header at start of line or EOF
            next_match = _HEADER_RE.search(raw, header_end)
            body_end = next_match.start() if next_match else len(raw)
            body = raw[header_end:body_end]
            # body may contain trailing `---\n\n`; we keep the body raw for
            # round-trip but split user/agent for callers that want it
            user_text, agent_text = _split_user_agent(body)
            try:
                ts = datetime.strptime(match.group("ts"), "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                continue
            sections.append(
                {
                    "ts": ts,
                    "ts_iso": match.group("ts"),
                    "chat_id": int(match.group("chat")),
                    "source_tag": match.group("tag"),
                    "user_text": user_text,
                    "agent_text": agent_text,
                    "raw": raw[match.start():body_end],
                }
            )
        return sections

    def _rewrite_sync(self, sections: list[dict]) -> None:
        """Rewrite hot.md keeping only the given sections (in order)."""
        parts = [_HEADER_PREAMBLE]
        for s in sections:
            parts.append(
                _format_section(
                    ts=s["ts"],
                    chat_id=s["chat_id"],
                    source_tag=s["source_tag"],
                    user_text=s["user_text"],
                    agent_text=s["agent_text"],
                    snippet_chars=self.snippet_chars,
                )
            )
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text("".join(parts), encoding="utf-8")
        tmp.replace(self.path)


_USER_RE = re.compile(r"\*\*User:\*\*\s*(.*?)(?=\n\n\*\*Agent:\*\*|\n---|\Z)", re.DOTALL)
_AGENT_RE = re.compile(r"\*\*Agent:\*\*\s*(.*?)(?=\n---|\Z)", re.DOTALL)


def _split_user_agent(body: str) -> tuple[str, str]:
    u = _USER_RE.search(body)
    a = _AGENT_RE.search(body)
    return (
        (u.group(1).strip() if u else ""),
        (a.group(1).strip() if a else ""),
    )
