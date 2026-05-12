"""Scheduled memory rotation jobs.

Schedule (UTC, configured in __main__.py via APScheduler):
    04:30  rotate_warm_to_cold      WARM sections >14 days → COLD
    05:00  trim_hot_to_warm         HOT entries >24h → WARM, then DELETE from HOT
    21:00  archive_cold             COLD >5KB → archive/YYYY-MM.md

HOT → WARM compaction runs aged HOT entries through Claude Sonnet via
:mod:`claude_agent.memory.summarize` to produce one-line facts. If the CLI
is unavailable, times out, or returns un-parseable output, each section
falls back per-entry to mechanical truncation in
:func:`claude_agent.memory.warm.format_entry`.
"""
from __future__ import annotations

from claude_agent.logging_setup import get_logger
from claude_agent.memory.cold import ColdMemory
from claude_agent.memory.hot import HotMemory
from claude_agent.memory.summarize import summarize_hot_sections
from claude_agent.memory.warm import WarmMemory

log = get_logger("memory.compress")


async def trim_hot_to_warm(
    hot: HotMemory,
    warm: WarmMemory,
    *,
    age_hours: int = 24,
    use_llm: bool = True,
) -> dict:
    """Move HOT sections older than `age_hours` to WARM, then DELETE from HOT.

    With ``use_llm=True`` (default) the aged sections are first sent to
    Claude Sonnet for single-line summarisation. Per-entry fallback to the
    mechanical truncation in :class:`WarmMemory` is automatic — including
    the case where the LLM call as a whole could not run.

    Returns ``{"moved": N, "deleted": N, "compressed_by_llm": int}`` where
    ``compressed_by_llm`` is the count of entries that got a true LLM
    summary (the rest fell back to mechanical lines). Safe to run repeatedly.
    """
    sections = await hot.read_older_than(hours=age_hours)
    if not sections:
        return {"moved": 0, "deleted": 0, "compressed_by_llm": 0}

    # Try LLM summarisation first. None means the call as a whole failed;
    # an inner-None means that specific entry failed to parse.
    compressed_lines: list[str | None] = [None] * len(sections)
    if use_llm:
        try:
            result = await summarize_hot_sections(sections)
        except Exception as exc:  # noqa: BLE001 — never let summarisation crash rotation
            log.warning("summarize_raised_falling_back", error=str(exc))
            result = None
        if result is not None and len(result) == len(sections):
            compressed_lines = result

    # Build WarmMemory entries; attach compressed_line where we have one.
    entries: list[dict] = []
    for s, line in zip(sections, compressed_lines):
        entry: dict = {
            "ts": s["ts_iso"],
            "source_tag": s["source_tag"],
            "user_text": s["user_text"],
            "agent_text": s["agent_text"],
        }
        if line:
            entry["compressed_line"] = line
        entries.append(entry)

    await warm.init()
    await warm.append_entries(entries)
    deleted = await hot.delete_older_than(hours=age_hours)

    llm_count = sum(1 for line in compressed_lines if line)
    log.info(
        "trim_hot_to_warm",
        workspace=str(hot.workspace),
        moved=len(entries),
        deleted=deleted,
        compressed_by_llm=llm_count,
    )
    return {
        "moved": len(entries),
        "deleted": deleted,
        "compressed_by_llm": llm_count,
    }


async def rotate_warm_to_cold(warm: WarmMemory, cold: ColdMemory, *, age_days: int = 14) -> dict:
    """Move WARM date-sections older than `age_days` to COLD."""
    sections = await warm.older_than_days(age_days)
    if not sections:
        return {"moved": 0}
    await cold.init()
    await cold.append_sections(sections)
    removed = await warm.remove_older_than_days(age_days)
    log.info(
        "rotate_warm_to_cold",
        workspace=str(warm.workspace),
        moved=len(sections),
        warm_removed=removed,
    )
    return {"moved": len(sections), "warm_removed": removed}


async def archive_cold(cold: ColdMemory, *, threshold_bytes: int = 5 * 1024) -> dict:
    archive_path = await cold.archive_if_large(threshold_bytes=threshold_bytes)
    if archive_path:
        log.info("archive_cold", workspace=str(cold.workspace), archive=archive_path)
        return {"archived": archive_path}
    return {"archived": None}
