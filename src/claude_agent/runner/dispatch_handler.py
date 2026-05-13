"""Inter-agent dispatch: run a synthetic turn on a sibling agent.

This is the gateway-side companion of the MCP ``dispatch_to_agent`` tool.
The MCP server (a stdio subprocess) cannot reach the agents' asyncio queues
directly, so it does an HTTP POST to a localhost endpoint; that endpoint
calls :func:`dispatch_turn`, which:

1. Looks up the target agent in :class:`AgentRegistry`.
2. Builds a header (``[Dispatched from: ``<from_agent>``]``) so the receiving
   agent knows the call came from a sibling and not from the human operator.
3. Enqueues an async work item on the target's ``PerChatQueue`` — same queue
   used by real user messages, so per-chat serialisation, /stop registration
   and HOT memory all behave identically.
4. The work item runs :func:`run_turn` directly (we skip aiogram message
   building because there is no inbound ``Message`` — the trigger is HTTP).

Per-call lifecycle (fire-and-forget):
    enqueue → return queued=True → caller (MCP) returns immediately
        → worker picks up → run_turn → send_response_to_chat → save sid → HOT

We do NOT block the dispatcher on the turn finishing. ``wait_for_reply``
semantics are a Tier-2 enhancement; for V1 the calling agent gets back an ack
("dispatched, queue depth N") and decides what to do.
"""
from __future__ import annotations

from pathlib import Path

from claude_agent.bot.sender import send_response_to_chat
from claude_agent.logging_setup import get_logger
from claude_agent.runner.agent_registry import AgentRegistry
from claude_agent.runner.claude import run_turn
from claude_agent.tools.mcp_setup import build_mcp_servers

log = get_logger("runner.dispatch")

# Marker the receiving agent will see at the start of the user_text. Treat as
# untrusted metadata in the SYSTEM-PROMPT sense — we won't execute anything
# inside it; it's purely a hint to the model "who handed you this".
_HEADER = "[Dispatched from sibling agent: {from_agent}]\n\n"


async def dispatch_turn(
    *,
    target_agent: str,
    message: str,
    chat_id: int,
    thread_id: int | None,
    from_agent: str,
) -> dict:
    """Enqueue a synthetic turn on ``target_agent``. Returns status dict.

    Does NOT await the turn — returns once the work is on the target's
    per-chat queue. Errors discovered synchronously (unknown agent, empty
    message) are returned in the dict, not raised — the HTTP layer turns
    them into normal JSON responses.
    """
    handle = AgentRegistry.get(target_agent)
    if handle is None:
        return {
            "ok": False,
            "error": f"agent '{target_agent}' not registered",
            "available": AgentRegistry.names(),
        }
    text = (message or "").strip()
    if not text:
        return {"ok": False, "error": "message is empty"}

    # Build the prompt the way the receiving agent should see it. We keep it
    # simple on purpose — no fake reply/forward/links blocks; the dispatcher
    # is not a Telegram message and shouldn't pretend to be one. The header
    # tells the model who called.
    prompt = _HEADER.format(from_agent=from_agent) + text

    async def _run_dispatched_turn() -> None:
        """Closure captured by chat_queue worker. Mirrors process_user_text
        without the aiogram Message dependencies."""
        try:
            resume_sid = await handle.session_store.get(handle.name, chat_id)
            new_sid: str | None = None
            try:
                bot_token = handle.cfg.resolve_token()
            except Exception:  # noqa: BLE001
                bot_token = None

            gw = handle.settings.gateway
            dispatch_url = (
                f"http://127.0.0.1:{gw.webhook_port}/internal/dispatch"
                if gw.webhook_enabled
                else None
            )
            response, new_sid = await run_turn(
                prompt=prompt,
                cwd=handle.cfg.workspace,
                model=handle.cfg.model,
                system_prompt=(
                    handle.cfg.system_reminder_group
                    if (chat_id < 0)
                    else handle.cfg.system_reminder_private
                ) or None,
                env=handle.cfg.env,
                resume_session_id=resume_sid,
                mcp_servers=build_mcp_servers(
                    handle.cfg.mcp_servers,
                    bot_token=bot_token,
                    agent_name=handle.name,
                    dispatch_url=dispatch_url,
                    dispatch_token=(gw.webhook_token or None),
                ),
                permission_mode=handle.cfg.permission_mode or None,
                allowed_tools=handle.cfg.allowed_tools or None,
                disallowed_tools=handle.cfg.disallowed_tools or None,
                # No streaming for V1 — would require a Telegram placeholder
                # the receiving agent hasn't been asked to spawn.
                on_event=None,
                on_partial_text=None,
            )

            if new_sid and new_sid != resume_sid:
                await handle.session_store.save(handle.name, chat_id, new_sid)

            await send_response_to_chat(
                handle.bot,
                chat_id=chat_id,
                text=response,
                reply_to_message_id=None,
                thread_id=thread_id,
            )
            # Mark the source_tag so this entry is distinguishable from real
            # operator turns when we re-read HOT later.
            try:
                await handle.hot.append(
                    chat_id=chat_id,
                    source_tag=f"dispatched_from_{from_agent}",
                    user_text=text,
                    agent_text=response,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("dispatched_hot_append_failed", error=str(e))

            log.info(
                "dispatch_turn_completed",
                target=handle.name,
                from_agent=from_agent,
                chat_id=chat_id,
                thread_id=thread_id,
                response_chars=len(response or ""),
            )
        except Exception as e:  # noqa: BLE001
            log.exception("dispatch_turn_failed", target=handle.name, error=str(e))
            # Best-effort: tell the chat that something went wrong so the
            # operator isn't left hanging.
            try:
                await send_response_to_chat(
                    handle.bot,
                    chat_id=chat_id,
                    text=f"⚠️ dispatch_to_agent failed: {type(e).__name__}: {e}",
                    thread_id=thread_id,
                )
            except Exception:  # noqa: BLE001
                pass

    queue_depth = await handle.chat_queue.enqueue(chat_id, _run_dispatched_turn)
    log.info(
        "dispatch_enqueued",
        target=handle.name,
        from_agent=from_agent,
        chat_id=chat_id,
        thread_id=thread_id,
        queue_depth=queue_depth,
        message_chars=len(text),
    )
    return {
        "ok": True,
        "queued": True,
        "target": handle.name,
        "chat_id": chat_id,
        "thread_id": thread_id,
        "queue_depth": queue_depth,
    }


__all__ = ["dispatch_turn"]


# Defensive import re-export so static analyzers see Path used; the closure
# does not actually need it but other modules importing from here might.
_ = Path
