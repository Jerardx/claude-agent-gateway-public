#!/usr/bin/env python3
"""MCP stdio server — exposes ``dispatch_to_agent`` for inter-agent calls.

Started by Claude Code SDK as a child process (one per agent that lists
``agent_dispatch`` in its ``mcp_servers``). It does NOT touch the gateway's
asyncio internals — instead it POSTs to the gateway's ``/internal/dispatch``
HTTP endpoint (see :mod:`claude_agent.runner.dispatch_server`).

Environment (set by ``mcp_setup.build_mcp_servers``):
    DISPATCH_URL    — full URL of the localhost endpoint (e.g.
                      ``http://127.0.0.1:9090/internal/dispatch``)
    DISPATCH_TOKEN  — optional bearer-style token; sent in the
                      ``X-Dispatch-Token`` header
    DISPATCH_FROM   — name of the CALLING agent ("amazon", "jer_mini_app"…)
                      so the receiving agent can see who sent the task

Protocol: JSON-RPC 2.0, newline-delimited; reads stdin, writes stdout.
"""
from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.request

DISPATCH_URL: str = os.environ.get(
    "DISPATCH_URL", "http://127.0.0.1:9090/internal/dispatch"
)
DISPATCH_TOKEN: str = os.environ.get("DISPATCH_TOKEN", "")
DISPATCH_FROM: str = os.environ.get("DISPATCH_FROM", "unknown")
HTTP_TIMEOUT_SEC: int = 10

TOOLS = [
    {
        "name": "dispatch_to_agent",
        "description": (
            "Send a task to a SIBLING agent running in the same ClaudeAgent gateway. "
            "Use this when the operator asks you to delegate work to a specific other "
            "agent by name (e.g. 'tell <agent> to do X', 'передай <agent>: …', "
            "'спроси <agent> про …'). The target agent will receive your message as a "
            "synthetic turn in the chat/thread you specify, process it like any user "
            "message, and reply there directly — you do NOT need to forward its answer. "
            "Fire-and-forget: returns immediately once the task is queued. Do NOT use "
            "for tasks you can do yourself — that's wasteful. Do NOT use to talk to the "
            "operator (that's the normal reply channel)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": (
                        "Target agent name exactly as in config/agents.json "
                        "(e.g. 'jer_mini_app'). Case-sensitive."
                    ),
                },
                "message": {
                    "type": "string",
                    "description": (
                        "The task/message in plain text. Write it as if you were the "
                        "operator addressing the target agent — be specific about what "
                        "you want done and what output you expect."
                    ),
                },
                "chat_id": {
                    "type": "string",
                    "description": (
                        "Telegram chat_id where the target agent should post its reply. "
                        "Usually the same chat_id you received the operator's message in "
                        "(see [Forum topic: ...] metadata)."
                    ),
                },
                "thread_id": {
                    "type": "string",
                    "description": (
                        "Forum topic thread_id if applicable. Omit for non-forum chats. "
                        "If the target agent has its own dedicated topic, pass that one."
                    ),
                },
            },
            "required": ["agent", "message", "chat_id"],
        },
    }
]


def _post_dispatch(payload: dict) -> str:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if DISPATCH_TOKEN:
        headers["X-Dispatch-Token"] = DISPATCH_TOKEN
    req = urllib.request.Request(
        DISPATCH_URL, data=body, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw)
            if data.get("ok"):
                qd = data.get("queue_depth", "?")
                target = data.get("target", payload.get("agent", "?"))
                return (
                    f"dispatched to '{target}'; queue depth after enqueue: {qd}. "
                    f"The agent will reply in chat {payload['chat_id']}"
                    + (
                        f" / thread {payload['thread_id']}"
                        if payload.get("thread_id")
                        else ""
                    )
                    + "."
                )
            err = data.get("error", "unknown error")
            avail = data.get("available")
            if avail:
                return f"ERROR: {err} (available agents: {', '.join(avail)})"
            return f"ERROR: {err}"
    except urllib.error.HTTPError as e:
        body_err = e.read().decode("utf-8", errors="replace")
        try:
            j = json.loads(body_err)
            err = j.get("error", body_err)
            avail = j.get("available")
            if avail:
                return f"ERROR: {err} (available agents: {', '.join(avail)})"
            return f"ERROR: HTTP {e.code}: {err}"
        except Exception:
            return f"ERROR: HTTP {e.code}: {body_err[:200]}"
    except urllib.error.URLError as e:
        return (
            f"ERROR: cannot reach dispatch endpoint ({DISPATCH_URL}). "
            f"Is gateway.webhook_enabled=true in agents.json? Details: {e}"
        )
    except Exception as e:  # noqa: BLE001
        return f"ERROR: {type(e).__name__}: {e}"


def _do_dispatch(args: dict) -> str:
    agent = str(args.get("agent", "")).strip()
    message = str(args.get("message", "")).strip()
    chat_id_raw = str(args.get("chat_id", "")).strip()
    thread_id_raw = args.get("thread_id")

    if not agent:
        return "ERROR: 'agent' is required"
    if not message:
        return "ERROR: 'message' is required"
    if not chat_id_raw:
        return "ERROR: 'chat_id' is required"

    try:
        chat_id = int(chat_id_raw)
    except ValueError:
        return f"ERROR: chat_id is not an integer: {chat_id_raw!r}"

    thread_id: int | None
    if thread_id_raw in (None, "", 0, "0"):
        thread_id = None
    else:
        try:
            thread_id = int(thread_id_raw)
        except (TypeError, ValueError):
            return f"ERROR: thread_id is not an integer: {thread_id_raw!r}"

    payload = {
        "agent": agent,
        "message": message,
        "chat_id": chat_id,
        "thread_id": thread_id,
        "from_agent": DISPATCH_FROM,
    }
    return _post_dispatch(payload)


# ── JSON-RPC plumbing (mirrors telegram_sender) ───────────────────────────────


def _write(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    sys.stdout.buffer.write(line.encode("utf-8"))
    sys.stdout.buffer.flush()


def _respond(msg_id, result) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id, code: int, message: str) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def _dispatch_jsonrpc(msg: dict) -> None:
    method: str = msg.get("method", "")
    msg_id = msg.get("id")
    params: dict = msg.get("params") or {}

    if method == "initialize":
        _respond(msg_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agent-dispatch", "version": "1.0.0"},
        })
    elif method == "initialized":
        pass
    elif method == "ping":
        if msg_id is not None:
            _respond(msg_id, {})
    elif method == "tools/list":
        _respond(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        name: str = params.get("name", "")
        args: dict = params.get("arguments") or {}
        if name == "dispatch_to_agent":
            text = _do_dispatch(args)
            is_err = text.startswith("ERROR")
            _respond(msg_id, {
                "content": [{"type": "text", "text": text}],
                "isError": is_err,
            })
        else:
            _error(msg_id, -32601, f"Unknown tool: {name}")
    elif msg_id is not None:
        _error(msg_id, -32601, f"Method not found: {method}")


def main() -> None:
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            _dispatch_jsonrpc(msg)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
