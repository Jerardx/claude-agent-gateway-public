"""Wrapper around claude-agent-sdk with session resume + event streaming."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

from claude_agent.logging_setup import get_logger

log = get_logger("runner.claude")

OnEvent = Callable[[Any], Awaitable[None]]
OnPartialText = Callable[[str], Awaitable[None]]


async def _drive_query(
    *,
    prompt: str,
    options: ClaudeAgentOptions,
    on_event: OnEvent | None,
    on_partial_text: OnPartialText | None = None,
) -> tuple[list[str], str | None]:
    """Run one query() pass and collect text + final session_id.

    `on_partial_text` receives each NEW TextBlock chunk as it arrives.
    """
    parts: list[str] = []
    new_sid: str | None = None
    async for message in query(prompt=prompt, options=options):
        if on_event is not None:
            try:
                await on_event(message)
            except Exception as e:  # noqa: BLE001
                log.debug("on_event_failed", error=str(e))
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, TextBlock):
                    parts.append(block.text)
                    if on_partial_text is not None:
                        try:
                            await on_partial_text(block.text)
                        except Exception as e:  # noqa: BLE001
                            log.debug("on_partial_text_failed", error=str(e))
        elif isinstance(message, ResultMessage):
            new_sid = getattr(message, "session_id", None) or new_sid
    return parts, new_sid


async def run_turn(
    prompt: str,
    *,
    cwd: str | Path,
    model: str,
    system_prompt: str | None = None,
    env: dict[str, str] | None = None,
    max_turns: int | None = None,
    resume_session_id: str | None = None,
    mcp_servers: dict[str, Any] | None = None,
    permission_mode: str | None = None,
    allowed_tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
    on_event: OnEvent | None = None,
    on_partial_text: OnPartialText | None = None,
) -> tuple[str, str | None]:
    """Run a single Claude turn. Returns (assistant_text, new_session_id).

    Pass `resume_session_id` to continue an existing conversation. The returned
    session_id (from ResultMessage) should be persisted by the caller.

    `on_event(message)` is awaited for every streaming SDK message — used by
    ProgressDisplay to render thinking/tools/todos/subagents in real time.
    Errors in the callback are logged but do not interrupt the turn.
    """
    # Lower the auto-compact threshold from the SDK default (800K) to 400K.
    # Claude Code starts losing instruction-following quality when context
    # bloats past ~50% of the window; compacting earlier trades a bit of
    # history for noticeably tighter follow-through on long sessions.
    # Per-agent override still wins because we setdefault() instead of [=].
    effective_env: dict[str, str] = dict(env or {})
    effective_env.setdefault("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "400000")

    base_kwargs: dict[str, Any] = dict(
        cwd=str(cwd),
        model=model,
        system_prompt=system_prompt,
        env=effective_env,
        max_turns=max_turns,
        mcp_servers=mcp_servers,
    )
    if permission_mode:
        base_kwargs["permission_mode"] = permission_mode
    if allowed_tools:
        base_kwargs["allowed_tools"] = allowed_tools
    if disallowed_tools:
        base_kwargs["disallowed_tools"] = disallowed_tools
    options = ClaudeAgentOptions(**base_kwargs, resume=resume_session_id)

    parts: list[str] = []
    new_sid: str | None = None

    try:
        parts, new_sid = await _drive_query(
            prompt=prompt,
            options=options,
            on_event=on_event,
            on_partial_text=on_partial_text,
        )
    except Exception as e:  # noqa: BLE001
        # Most common failure on this path is `--resume <sid>` pointing to a
        # session_id that no longer exists in Claude Code's per-workspace
        # session store (e.g. the workspace was changed). Retry once without
        # resume — that starts a fresh conversation but keeps the bot working.
        if resume_session_id:
            log.warning(
                "claude_resume_failed_retrying_fresh",
                resume=resume_session_id,
                error=str(e),
            )
            options = ClaudeAgentOptions(**base_kwargs, resume=None)
            try:
                parts, new_sid = await _drive_query(
                    prompt=prompt,
                    options=options,
                    on_event=on_event,
                    on_partial_text=on_partial_text,
                )
            except Exception as e2:  # noqa: BLE001
                log.exception("claude_sdk_failed_after_retry", error=str(e2))
                return f"[runner error] {e2}", new_sid
        else:
            log.exception("claude_sdk_failed", error=str(e))
            return f"[runner error] {e}", new_sid

    text = "\n".join(parts).strip() or "[empty response]"
    return text, new_sid
