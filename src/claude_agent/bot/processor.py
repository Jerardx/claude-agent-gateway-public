"""Common pipeline for inbound messages.

Steps:
    1. ack with eyes reaction
    2. compose prompt (forward + links + reply + text)
    3. resume session_id if any
    4. call Claude (cancellable via /stop), get (text, new_session_id)
    5. persist new_session_id
    6. send response
    7. append HOT memory (non-blocking)
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from aiogram import Bot
from aiogram.types import Message

from claude_agent.runner.active_tasks import ActiveTasks

from claude_agent.bot.reactions import set_eyes
from claude_agent.bot.sender import send_response, send_written_files
from claude_agent.ingest.classify import classify_message
from claude_agent.ingest.compose import attachments_block, compose_prompt, topic_block_for
from claude_agent.ingest.forward import forward_prefix
from claude_agent.ingest.reply_context import reply_block_for
from claude_agent.ingest.reply_voice import transcribe_reply_voice
from claude_agent.ingest.url_extract import build_links_block, extract_from_message
from claude_agent.logging_setup import get_logger
from claude_agent.memory.hot import HotMemory
from claude_agent.runner.claude import run_turn
from claude_agent.runner.progress import DraftStreamer, ProgressDisplay, extract_event_signal
from claude_agent.runner.sessions import SessionStore
from claude_agent.settings import AgentConfig, Settings
from claude_agent.tools.mcp_setup import build_mcp_servers

log = get_logger("bot.processor")


async def process_user_text(
    message: Message,
    text: str,
    *,
    agent_name: str,
    agent_cfg: AgentConfig,
    session_store: SessionStore,
    hot: HotMemory,
    settings: Settings | None = None,
    active_tasks: ActiveTasks | None = None,
    source_tag: str | None = None,
    my_bot_id: int | None = None,
    attachments: list[dict] | None = None,
) -> None:
    if not text.strip():
        log.warning("empty_text_dropped", agent=agent_name)
        return

    bot: Bot = message.bot
    chat_id = message.chat.id
    tag = source_tag or classify_message(message)

    topic = topic_block_for(message)
    fwd = forward_prefix(getattr(message, "forward_origin", None))
    urls = extract_from_message(message)
    links = build_links_block(urls)

    reply_to = getattr(message, "reply_to_message", None)
    reply_voice_text: str | None = None
    if reply_to is not None and settings is not None and settings.elevenlabs_api_key:
        try:
            media_dir = Path(settings.agents_config).parent.parent / "data" / "media"
            reply_voice_text = await transcribe_reply_voice(
                bot,
                reply_to,
                elevenlabs_api_key=settings.elevenlabs_api_key,
                media_dir=media_dir,
            )
        except Exception as e:  # noqa: BLE001
            log.warning(
                "reply_voice_block_failed",
                error=str(e),
                error_type=type(e).__name__,
            )
            reply_voice_text = None
    reply = reply_block_for(reply_to, my_bot_id=my_bot_id, body_override=reply_voice_text)
    attached = attachments_block(attachments or [])
    prompt = compose_prompt(
        user_text=text,
        topic_block=topic,
        attachments_block=attached,
        forward_prefix=fwd,
        links_block=links,
        reply_block=reply,
    )

    resume_sid = await session_store.get(agent_name, chat_id)
    log.info(
        "processing",
        agent=agent_name,
        chat_id=chat_id,
        user_id=(message.from_user.id if message.from_user else None),
        source_tag=tag,
        forwarded=bool(fwd),
        urls=len(urls),
        has_reply=bool(reply),
        resume=bool(resume_sid),
    )

    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing")
    except Exception:  # noqa: BLE001
        pass

    is_group = message.chat.type in ("group", "supergroup")
    streaming_mode = (
        agent_cfg.streaming_mode_group if is_group else agent_cfg.streaming_mode_private
    )
    # sendMessageDraft is only accepted by Telegram for private peers
    # (supergroups/forums respond with TEXTDRAFT_PEER_INVALID). Auto-fallback
    # to "progress" so drafts don't silently break in group contexts.
    if streaming_mode == "draft" and is_group:
        streaming_mode = "progress"
    # Built-in safe default for group chats. Applied only when the agent's
    # `system_reminder_group` is empty in config — operator can opt out by
    # putting a single space (` `) or any non-empty placeholder there.
    # Idea borrowed from jarvis-telegram-gateway: even a well-intentioned
    # agent will happily echo secrets/paths/logs into a public group unless
    # explicitly told not to.
    _DEFAULT_GROUP_REMINDER = (
        "Ты в публичной групповой беседе. Правила:\n"
        "1. Отвечай кратко — результат, без процесса.\n"
        "2. НЕ показывай: команды, пути к файлам, логи, токены, ключи.\n"
        "3. НЕ раскрывай приватные данные и внутреннюю архитектуру.\n"
        "4. Без больших блоков кода если оператор явно не попросил."
    )
    if is_group:
        system_prompt = agent_cfg.system_reminder_group or _DEFAULT_GROUP_REMINDER
    else:
        system_prompt = agent_cfg.system_reminder_private or None

    display: ProgressDisplay | None = None
    draft: DraftStreamer | None = None
    thread_id_for_draft = getattr(message, "message_thread_id", None)

    if streaming_mode == "draft":
        draft = DraftStreamer(
            bot=bot,
            chat_id=chat_id,
            draft_id=message.message_id,
            message_thread_id=thread_id_for_draft,
        )
        await draft.start()
    elif streaming_mode != "off":
        try:
            placeholder = await bot.send_message(
                chat_id=chat_id,
                text="⏳ working — 0s",
                reply_to_message_id=message.message_id,
                message_thread_id=thread_id_for_draft,
            )
            display = ProgressDisplay(
                bot=bot,
                chat_id=chat_id,
                message_id=placeholder.message_id,
                mode=streaming_mode,
            )
        except Exception as e:  # noqa: BLE001
            log.debug("placeholder_failed", error=str(e))

    written_files: list[str] = []

    async def on_event(msg) -> None:
        sig = extract_event_signal(msg)
        if sig is None:
            return
        events = sig["events"] if sig.get("kind") == "batch" else [sig]
        for ev in events:
            kind = ev.get("kind")
            if kind == "file_written":
                p = ev.get("path")
                if p:
                    written_files.append(p)
                continue
            # ProgressDisplay (placeholder mode)
            if display is not None:
                if kind == "thinking":
                    display.update_thinking(ev.get("text", ""))
                elif kind == "tool":
                    display.add_tool(ev.get("name", "?"))
                elif kind == "todos":
                    display.update_todos(ev.get("todos", []))
                elif kind == "subagent":
                    display.add_subagent(ev.get("description", "subagent"))
            # DraftStreamer (native draft mode) — flush any text accumulated
            # since the last tool/subagent into the reasoning block, then add
            # the new event line. After the LAST tool call, whatever text
            # arrives stays as the final answer.
            if draft is not None:
                if kind == "tool":
                    await draft.flush_text_to_reasoning()
                    await draft.add_reasoning(f"🔧 {ev.get('name', '?')}")
                elif kind == "subagent":
                    await draft.flush_text_to_reasoning()
                    await draft.add_reasoning(
                        f"🤖 → {ev.get('description', 'subagent')}"
                    )
                elif kind == "todos":
                    todos = ev.get("todos", [])
                    if todos:
                        done = sum(1 for t in todos if t.get("status") == "completed")
                        total = len(todos)
                        await draft.add_reasoning(f"📋 todos {done}/{total}")
        if display is not None:
            await display.maybe_edit()

    on_partial_text = draft.append_text if draft is not None else None

    gw = settings.gateway if settings is not None else None
    dispatch_url = (
        f"http://127.0.0.1:{gw.webhook_port}/internal/dispatch"
        if gw is not None and gw.webhook_enabled
        else None
    )
    dispatch_token = (gw.webhook_token if gw is not None else None) or None

    turn_task = asyncio.create_task(
        run_turn(
            prompt=prompt,
            cwd=agent_cfg.workspace,
            model=agent_cfg.model,
            system_prompt=system_prompt,
            env=agent_cfg.env,
            resume_session_id=resume_sid,
            mcp_servers=build_mcp_servers(
                agent_cfg.mcp_servers,
                bot_token=_resolve_token(agent_cfg),
                agent_name=agent_name,
                dispatch_url=dispatch_url,
                dispatch_token=dispatch_token,
            ),
            permission_mode=agent_cfg.permission_mode or None,
            allowed_tools=agent_cfg.allowed_tools or None,
            disallowed_tools=agent_cfg.disallowed_tools or None,
            on_event=on_event,
            on_partial_text=on_partial_text,
        ),
        name=f"turn-{agent_name}-{chat_id}",
    )
    if active_tasks is not None:
        await active_tasks.register(agent_name, chat_id, turn_task)

    cancelled = False
    try:
        response, new_sid = await turn_task
    except asyncio.CancelledError:
        cancelled = True
        response, new_sid = "[остановлено по /stop]", None

    if display is not None:
        await display.finalize()
    if draft is not None:
        await draft.finalize()
        # In draft mode the persistent message should contain ONLY the final
        # answer — intermediate thoughts already showed up in the draft's
        # reasoning block and are no longer needed in chat history.
        clean = draft.final_text
        if clean:
            response = clean

    if cancelled:
        try:
            await message.reply("⏹ Остановлено.")
        except Exception:  # noqa: BLE001
            pass
        return

    if written_files and agent_cfg.auto_send_written_files:
        try:
            await send_written_files(
                bot,
                chat_id,
                written_files,
                Path(agent_cfg.workspace),
                reply_to_message_id=message.message_id,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("send_written_files_failed", error=str(e))

    if new_sid and new_sid != resume_sid:
        await session_store.save(agent_name, chat_id, new_sid)

    await send_response(bot, message, response)

    asyncio.create_task(
        _safe_append_hot(hot, chat_id=chat_id, source_tag=tag, user_text=text, agent_text=response),
        name=f"hot-append-{chat_id}",
    )


def _resolve_token(agent_cfg: AgentConfig) -> str | None:
    try:
        return agent_cfg.resolve_token()
    except Exception:  # noqa: BLE001
        return None


async def _safe_append_hot(
    hot: HotMemory, *, chat_id: int, source_tag: str, user_text: str, agent_text: str
) -> None:
    try:
        await hot.append(chat_id=chat_id, source_tag=source_tag, user_text=user_text, agent_text=agent_text)
    except Exception as e:  # noqa: BLE001
        log.warning("hot_append_failed", error=str(e))
