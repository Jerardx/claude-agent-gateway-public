"""Live progress display for long Claude turns.

ProgressDisplay edits a placeholder Telegram message in-place as Claude streams
events: thinking text, tool calls, TodoWrite plans, and Agent-tool subagent
dispatches. Edits are throttled (default 5s) to stay under Telegram rate limits.

Streaming modes:
    off       — no placeholder, no edits
    partial   — counts tool calls, no thinking text
    progress  — full display: thinking + tool detail + todos + subagents
    draft     — native Telegram streaming via sendMessageDraft (private chats
                only — the API rejects drafts in groups/forums)
"""
from __future__ import annotations

import html
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot

from claude_agent.bot.secrets_mask import mask as mask_secrets
from claude_agent.logging_setup import get_logger

log = get_logger("runner.progress")


@dataclass
class ProgressState:
    started_at: float = field(default_factory=time.monotonic)
    last_thinking: str = ""
    tools_used: list[str] = field(default_factory=list)
    todos: list[dict] = field(default_factory=list)
    subagents: list[str] = field(default_factory=list)

    def elapsed_sec(self) -> int:
        return int(time.monotonic() - self.started_at)


def _trim(s: str, limit: int) -> str:
    s = s.replace("\n", " ").strip()
    if len(s) > limit:
        return s[:limit - 1] + "…"
    return s


def render_progress(state: ProgressState, mode: str) -> str:
    lines: list[str] = [f"⏳ working — {state.elapsed_sec()}s"]

    if mode == "progress" and state.last_thinking:
        lines.append(f"💭 {_trim(state.last_thinking, 140)}")

    if state.tools_used:
        counts = Counter(state.tools_used)
        if mode == "partial":
            lines.append(f"▸ tool calls: {sum(counts.values())}")
        else:
            top = ", ".join(f"{name} ×{n}" if n > 1 else name
                            for name, n in counts.most_common(4))
            lines.append(f"▸ {top}")

    if mode == "progress" and state.todos:
        done = sum(1 for t in state.todos if t.get("status") == "completed")
        total = len(state.todos)
        if total:
            bar_len = 10
            filled = round(bar_len * done / total)
            bar = "▰" * filled + "▱" * (bar_len - filled)
            lines.append(f"📋 {bar} {done}/{total}")
            in_prog = next((t for t in state.todos if t.get("status") == "in_progress"), None)
            if in_prog:
                lines.append(f"  [→] {_trim(in_prog.get('content', ''), 60)}")
            else:
                pending = next((t for t in state.todos if t.get("status") == "pending"), None)
                if pending:
                    lines.append(f"  [ ] {_trim(pending.get('content', ''), 60)}")

    if mode == "progress" and state.subagents:
        names = ", ".join(_trim(n, 30) for n in state.subagents[-3:])
        lines.append(f"🤖 {names}")

    return "\n".join(lines)


class ProgressDisplay:
    """Edits a placeholder message in-place with throttling."""

    def __init__(
        self,
        *,
        bot: Bot,
        chat_id: int,
        message_id: int,
        mode: str = "progress",
        throttle_sec: float = 5.0,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.message_id = message_id
        self.mode = mode
        self.throttle_sec = throttle_sec
        self.state = ProgressState()
        self._last_edit = 0.0
        self._last_text = ""
        self._dirty = False

    def update_thinking(self, text: str) -> None:
        if text and text != self.state.last_thinking:
            self.state.last_thinking = text
            self._dirty = True

    def add_tool(self, name: str) -> None:
        self.state.tools_used.append(name)
        self._dirty = True

    def update_todos(self, todos: list[dict]) -> None:
        self.state.todos = todos
        self._dirty = True

    def add_subagent(self, description: str) -> None:
        self.state.subagents.append(description)
        self._dirty = True

    async def maybe_edit(self, *, force: bool = False) -> None:
        if self.mode == "off":
            return
        now = time.monotonic()
        if not self._dirty:
            return
        if not force and (now - self._last_edit) < self.throttle_sec:
            return

        text = mask_secrets(render_progress(self.state, self.mode))
        if text == self._last_text:
            self._dirty = False
            return

        self._last_edit = now
        self._dirty = False
        self._last_text = text
        try:
            await self.bot.edit_message_text(
                chat_id=self.chat_id,
                message_id=self.message_id,
                text=text,
            )
        except Exception as e:  # noqa: BLE001
            log.debug("progress_edit_failed", error=str(e))

    async def finalize(self) -> None:
        if self.mode == "off":
            return
        try:
            await self.bot.delete_message(chat_id=self.chat_id, message_id=self.message_id)
        except Exception as e:  # noqa: BLE001
            log.debug("progress_delete_failed", error=str(e))


class DraftStreamer:
    """Native Telegram streaming via sendMessageDraft (Bot API 9.5+).

    Unlike ProgressDisplay (which edits a placeholder showing meta-progress),
    this streams the actual assistant text into Telegram's native draft
    preview — the user sees characters appear with built-in typing animation.

    The draft is ephemeral (~30s server-side), but updating it with the same
    `draft_id` keeps the preview alive and animates the text growth. After
    Claude finishes, the caller must send a regular sendMessage with the
    final text — the draft itself does NOT persist in chat history.
    """

    # Telegram caps message text at 4096; leave a small safety margin.
    _TG_TEXT_CAP = 4000

    # Telegram caps a single message at 4096 chars. We render reasoning + text
    # together; if the combined render is too big we trim reasoning down first
    # and finally truncate text from the head.
    _MAX_REASONING_LINES = 30
    _RES_BLOCK_CAP = 1500  # chars allotted to the reasoning block max

    def __init__(
        self,
        *,
        bot: Bot,
        chat_id: int,
        draft_id: int,
        message_thread_id: int | None = None,
        throttle_sec: float = 0.5,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.draft_id = draft_id
        self.message_thread_id = message_thread_id
        self.throttle_sec = throttle_sec
        self._text = ""
        self._reasoning: list[str] = []
        self._last_send = 0.0
        self._last_sent_text = ""
        self._dirty = False
        self._started = False
        self._flush_count = 0

    async def start(self) -> None:
        """Send empty draft → Telegram shows native 'Thinking…' placeholder."""
        log.info(
            "draft_start_attempt",
            chat_id=self.chat_id,
            draft_id=self.draft_id,
            thread_id=self.message_thread_id,
        )
        try:
            await self.bot.send_message_draft(
                chat_id=self.chat_id,
                draft_id=self.draft_id,
                text="",
                message_thread_id=self.message_thread_id,
            )
            self._started = True
            log.info("draft_start_ok", chat_id=self.chat_id, draft_id=self.draft_id)
        except Exception as e:  # noqa: BLE001
            log.warning(
                "draft_start_failed",
                error=str(e),
                error_type=type(e).__name__,
                chat_id=self.chat_id,
                draft_id=self.draft_id,
                thread_id=self.message_thread_id,
            )

    async def append_text(self, chunk: str) -> None:
        """Append a chunk to the *current* assistant-text section (under the
        reasoning block). Chunks accumulate until a tool call arrives — then
        `flush_text_to_reasoning()` moves them up into the reasoning block.
        """
        if not chunk:
            return
        self._text = (self._text + "\n" + chunk).strip() if self._text else chunk
        self._dirty = True
        await self._maybe_flush()

    async def flush_text_to_reasoning(self) -> None:
        """Move the currently accumulated text into the reasoning log.

        Called right before recording a tool call: text generated *between*
        tool calls is intermediate thinking, not the final answer. After the
        last tool call, whatever text accumulates stays in `_text` and becomes
        the final response.
        """
        if not self._text:
            return
        self._reasoning.append(self._text)
        self._text = ""
        self._dirty = True

    async def add_reasoning(self, line: str) -> None:
        """Append a line (e.g. tool name) to the reasoning log."""
        line = line.strip()
        if not line:
            return
        self._reasoning.append(line)
        self._dirty = True
        await self._maybe_flush()

    @property
    def final_text(self) -> str:
        """Text that should be sent as the persistent final message.

        After a turn finishes, `_text` contains only the assistant chunks that
        arrived after the last tool call (intermediate thoughts already moved
        into `_reasoning`). That is the clean final answer.
        """
        return self._text.strip()

    def _render(self) -> str:
        """Render reasoning + text as HTML for the draft body."""
        parts: list[str] = []
        if self._reasoning:
            recent = self._reasoning[-self._MAX_REASONING_LINES:]
            joined = "\n".join(recent)
            if len(joined) > self._RES_BLOCK_CAP:
                joined = "…" + joined[-(self._RES_BLOCK_CAP - 1):]
            parts.append(f"<pre><code>{html.escape(joined)}</code></pre>")
        if self._text:
            parts.append(html.escape(self._text))
        body = "\n\n".join(parts)
        if len(body) > self._TG_TEXT_CAP:
            # Truncate from the assistant text head, keep reasoning intact.
            overflow = len(body) - self._TG_TEXT_CAP
            if self._text and overflow < len(self._text):
                trimmed_text = "…" + html.escape(self._text)[overflow + 1:]
                pieces: list[str] = []
                if self._reasoning:
                    pieces.append(parts[0])
                pieces.append(trimmed_text)
                body = "\n\n".join(pieces)
            else:
                body = body[-self._TG_TEXT_CAP:]
        return body

    async def _maybe_flush(self, *, force: bool = False) -> None:
        if not self._dirty:
            return
        now = time.monotonic()
        if not force and (now - self._last_send) < self.throttle_sec:
            return

        text = mask_secrets(self._render())
        # Empty body = "Thinking…" placeholder — only sent by start().
        if not text:
            self._dirty = False
            return
        if text == self._last_sent_text:
            self._dirty = False
            return

        self._last_send = now
        self._dirty = False
        self._last_sent_text = text
        try:
            await self.bot.send_message_draft(
                chat_id=self.chat_id,
                draft_id=self.draft_id,
                text=text,
                parse_mode="HTML",
                message_thread_id=self.message_thread_id,
            )
            self._flush_count += 1
        except Exception as e:  # noqa: BLE001
            log.warning(
                "draft_flush_failed",
                error=str(e),
                error_type=type(e).__name__,
                draft_id=self.draft_id,
                text_len=len(text),
            )

    async def finalize(self) -> None:
        """Flush the last pending update; the draft itself expires on its own."""
        await self._maybe_flush(force=True)
        log.info(
            "draft_finalize",
            draft_id=self.draft_id,
            flush_count=self._flush_count,
            reasoning_lines=len(self._reasoning),
            final_len=len(self._text),
        )


def extract_event_signal(message: Any) -> dict | None:
    """Pull thinking/tool/todo/subagent signals from a Claude SDK message.

    Returns a dict like:
        {"kind": "thinking", "text": "..."}
        {"kind": "tool", "name": "Read"}
        {"kind": "todos", "todos": [...]}
        {"kind": "subagent", "description": "..."}
        {"kind": "file_written", "path": "/abs/path/to/file"}
    or None if the message has no progress-relevant content.
    """
    try:
        from claude_agent_sdk import (
            AssistantMessage,
            TextBlock,
            ToolUseBlock,
        )
    except ImportError:
        return None

    if not isinstance(message, AssistantMessage):
        return None

    signals: list[dict] = []
    for block in message.content:
        if isinstance(block, TextBlock):
            signals.append({"kind": "thinking", "text": block.text})
        elif isinstance(block, ToolUseBlock):
            name = getattr(block, "name", "?")
            tinput = getattr(block, "input", {}) or {}
            if name == "TodoWrite":
                signals.append({"kind": "todos", "todos": tinput.get("todos", [])})
            elif name == "Task":
                desc = tinput.get("description") or tinput.get("subagent_type") or "subagent"
                signals.append({"kind": "subagent", "description": str(desc)})
            else:
                signals.append({"kind": "tool", "name": name})
                if name == "Write":
                    path = tinput.get("file_path")
                    if path:
                        signals.append({"kind": "file_written", "path": str(path)})

    if len(signals) == 1:
        return signals[0]
    if signals:
        return {"kind": "batch", "events": signals}
    return None
