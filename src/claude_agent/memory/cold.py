"""COLD memory — long-term archive of trimmed WARM sections.

File: <workspace>/_memory/cold.md
Archives: <workspace>/_memory/archive/YYYY-MM.md (when cold.md grows >5KB)
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from claude_agent.logging_setup import get_logger

log = get_logger("memory.cold")

_HEADER = "# COLD memory\n\n_Long-term archive — sections older than 14 days from WARM._\n\n"
_ARCHIVE_THRESHOLD_BYTES = 5 * 1024


class ColdMemory:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)
        self.path = self.workspace / "data" / "memory" / "cold.md"
        self.archive_dir = self.workspace / "data" / "memory" / "archive"
        self._lock = asyncio.Lock()

    async def init(self) -> None:
        await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(_HEADER, encoding="utf-8")

    async def append_sections(self, sections: list[str]) -> None:
        """Append already-formatted markdown blocks from WARM."""
        if not sections:
            return
        async with self._lock:
            await asyncio.to_thread(self._append_sync, sections)

    def _append_sync(self, sections: list[str]) -> None:
        existing = self.path.read_text(encoding="utf-8") if self.path.exists() else _HEADER
        new_text = existing.rstrip() + "\n\n" + "\n\n".join(s.strip() for s in sections) + "\n"
        self.path.write_text(new_text, encoding="utf-8")

    async def size_bytes(self) -> int:
        return await asyncio.to_thread(self._size_sync)

    def _size_sync(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0

    async def archive_if_large(self, threshold_bytes: int = _ARCHIVE_THRESHOLD_BYTES) -> str | None:
        """Move COLD content into archive/YYYY-MM.md if file >threshold. Returns archive path or None."""
        async with self._lock:
            return await asyncio.to_thread(self._archive_sync, threshold_bytes)

    def _archive_sync(self, threshold_bytes: int) -> str | None:
        if not self.path.exists():
            return None
        size = self.path.stat().st_size
        if size <= threshold_bytes:
            return None

        content = self.path.read_text(encoding="utf-8")
        ym = datetime.now(timezone.utc).strftime("%Y-%m")
        archive_path = self.archive_dir / f"{ym}.md"
        archive_path.parent.mkdir(parents=True, exist_ok=True)

        if archive_path.exists():
            existing = archive_path.read_text(encoding="utf-8")
            archive_path.write_text(existing.rstrip() + "\n\n" + content.strip() + "\n", encoding="utf-8")
        else:
            archive_path.write_text(content, encoding="utf-8")

        # Reset cold.md to header only
        self.path.write_text(_HEADER, encoding="utf-8")
        return str(archive_path)
