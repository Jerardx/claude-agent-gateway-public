#!/usr/bin/env python3
"""MCP stdio server — exposes telegram_send_file tool.

Started by the Claude Code SDK as a child process via stdio transport.
The bot token is injected as TELEGRAM_BOT_TOKEN env var by mcp_setup.py.

Protocol: JSON-RPC 2.0, newline-delimited (one JSON object per line).
Reads from stdin, writes to stdout — no HTTP, no ports.
"""
from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────
BOT_TOKEN: str = os.environ.get("TELEGRAM_BOT_TOKEN", "")
MAX_FILE_BYTES: int = 50 * 1024 * 1024  # Telegram Bot API hard limit
PHOTO_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp"})

# ── Tool schema ───────────────────────────────────────────────────────────────
TOOLS = [
    {
        "name": "telegram_send_file",
        "description": (
            "Send a file (document or image) to a Telegram chat. "
            "Use this when the user asks to receive/download/send a file, report, chart, "
            "or any other artifact. Find or create the file, then call this tool with its "
            "absolute path. Images (.jpg/.png/.gif/.webp) are sent as photos (inline preview); "
            "everything else is sent as a document. Max 50 MB."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute path to the file to send.",
                },
                "chat_id": {
                    "type": "string",
                    "description": (
                        "Telegram chat_id from the inbound message context "
                        "(e.g. '-1001234567890'). Always present in [Forum topic: …] metadata."
                    ),
                },
                "thread_id": {
                    "type": "string",
                    "description": (
                        "Forum topic thread_id, if the conversation is in a forum topic "
                        "(e.g. '18'). Omit for regular chats."
                    ),
                },
                "caption": {
                    "type": "string",
                    "description": "Optional short caption shown under the file.",
                },
            },
            "required": ["path", "chat_id"],
        },
    }
]

# ── Telegram send ─────────────────────────────────────────────────────────────

def _send_file(
    path: str,
    chat_id: str,
    thread_id: str | None,
    caption: str,
) -> str:
    if not BOT_TOKEN:
        return "ERROR: TELEGRAM_BOT_TOKEN is not set — cannot send file"

    p = Path(path)
    if not p.exists():
        return f"ERROR: file not found: {path}"
    if not p.is_file():
        return f"ERROR: path is not a file: {path}"

    size = p.stat().st_size
    if size > MAX_FILE_BYTES:
        return f"ERROR: file too large ({size // 1024 // 1024} MB > 50 MB)"

    ext = p.suffix.lower()
    is_photo = ext in PHOTO_EXTS
    api_method = "sendPhoto" if is_photo else "sendDocument"
    field_name = "photo" if is_photo else "document"

    # Build multipart body manually — no third-party deps
    boundary = "TgSenderBnd7x9q"
    CRLF = b"\r\n"

    def _field(name: str, value: str) -> bytes:
        return (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode("utf-8")

    buf = io.BytesIO()
    buf.write(_field("chat_id", chat_id))
    if thread_id:
        buf.write(_field("message_thread_id", thread_id))
    if caption:
        buf.write(_field("caption", caption))

    buf.write(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{p.name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
    )
    with p.open("rb") as fh:
        buf.write(fh.read())
    buf.write(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    body = buf.getvalue()
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{api_method}"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            msg_id = data["result"]["message_id"]
            return f"sent ok — message_id={msg_id}"
    except urllib.error.HTTPError as e:
        body_err = e.read().decode("utf-8", errors="replace")
        return f"ERROR: Telegram API {e.code}: {body_err}"
    except Exception as e:  # noqa: BLE001
        return f"ERROR: {type(e).__name__}: {e}"


# ── JSON-RPC helpers ──────────────────────────────────────────────────────────

def _write(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    sys.stdout.buffer.write(line.encode("utf-8"))
    sys.stdout.buffer.flush()


def _respond(msg_id, result) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id, code: int, message: str) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


# ── Request dispatch ──────────────────────────────────────────────────────────

def _dispatch(msg: dict) -> None:
    method: str = msg.get("method", "")
    msg_id = msg.get("id")          # None → notification (no response)
    params: dict = msg.get("params") or {}

    if method == "initialize":
        _respond(msg_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "telegram-sender", "version": "1.0.0"},
        })

    elif method == "initialized":
        pass  # notification — no response needed

    elif method == "ping":
        if msg_id is not None:
            _respond(msg_id, {})

    elif method == "tools/list":
        _respond(msg_id, {"tools": TOOLS})

    elif method == "tools/call":
        name: str = params.get("name", "")
        args: dict = params.get("arguments") or {}

        if name == "telegram_send_file":
            result_text = _send_file(
                path=str(args.get("path", "")),
                chat_id=str(args.get("chat_id", "")),
                thread_id=str(args["thread_id"]) if args.get("thread_id") else None,
                caption=str(args.get("caption", "")),
            )
            is_err = result_text.startswith("ERROR")
            _respond(msg_id, {
                "content": [{"type": "text", "text": result_text}],
                "isError": is_err,
            })
        else:
            _error(msg_id, -32601, f"Unknown tool: {name}")

    elif msg_id is not None:
        _error(msg_id, -32601, f"Method not found: {method}")


# ── Main loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    # Force UTF-8 on stdin so non-ASCII paths/text don't crash on Windows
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
            _dispatch(msg)
        except Exception:  # noqa: BLE001
            pass  # never crash the server loop


if __name__ == "__main__":
    main()
