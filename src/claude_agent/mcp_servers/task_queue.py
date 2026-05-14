#!/usr/bin/env python3
"""MCP stdio server — read-only window into the gateway's task queue.

Designed for an orchestrator-style agent (e.g. ``cartman_cto``) that
needs to answer "what's everyone doing right now?" without grinding
through ``/tasks`` in chat. Three tools:

* ``get_tasks(...)``    — listing with optional filters / summary
* ``get_task(task_id)`` — full task + audit events for one row
* ``tasks_summary(...)``— per-agent ``{pending, in_progress, done, ...}``
                          counters; cheapest way to ask "who's busy?"

All three POST/GET to the gateway's ``/internal/tasks/*`` endpoints,
which run on the same loopback aiohttp app as ``/internal/dispatch``.
No DB credentials live in this subprocess — the gateway is the single
writer of ``data/gateway.db`` and stays the single reader for now too.

Environment (set by ``mcp_setup.build_mcp_servers``):

    TASKS_URL    — base URL, default ``http://127.0.0.1:9090/internal/tasks``
    TASKS_TOKEN  — optional bearer-style token; sent as
                   ``X-Dispatch-Token`` (we share the dispatch token to
                   avoid wiring a second secret)

Protocol: JSON-RPC 2.0, newline-delimited; reads stdin, writes stdout —
identical handshake to ``agent_dispatch.py``.
"""
from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

TASKS_URL: str = os.environ.get(
    "TASKS_URL", "http://127.0.0.1:9090/internal/tasks"
).rstrip("/")
TASKS_TOKEN: str = os.environ.get("TASKS_TOKEN", "")
HTTP_TIMEOUT_SEC: int = 10


TOOLS = [
    {
        "name": "get_tasks",
        "description": (
            "Read recent tasks from the gateway's persistent queue. Use this "
            "when the operator asks about queue state, agent workload, or "
            "what's pending vs in_progress vs done. All filters are optional "
            "and combine with AND.\n\n"
            "Pass ``summary_only=true`` to get only counters "
            "(``{total, by_status: {...}}``) without the item bodies — useful "
            "when you want \"how many failed today?\" without dragging full "
            "rows into context.\n\n"
            "Tasks are returned newest-first. ``limit`` defaults to 20 and "
            "caps at 200."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": (
                        "Narrow to one agent (config key, e.g. "
                        "'kyle_research'). Omit for all agents."
                    ),
                },
                "status": {
                    "type": "string",
                    "enum": [
                        "pending",
                        "in_progress",
                        "done",
                        "failed",
                        "cancelled",
                    ],
                    "description": "Narrow to one status. Omit for all.",
                },
                "created_by": {
                    "type": "string",
                    "description": (
                        "Narrow to a specific creator. Examples: 'operator' "
                        "(human via Mini App / dispatch), an agent name "
                        "('cartman_cto') for inter-agent dispatches, 'api' "
                        "for tasks born from the REST endpoint."
                    ),
                },
                "since": {
                    "type": "string",
                    "description": (
                        "ISO 8601 lower bound on created_at (e.g. "
                        "'2026-05-13T00:00:00Z'). Inclusive. Useful for "
                        "'what was created today?'"
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 20,
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                },
                "summary_only": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "If true, return ``{total, by_status}`` aggregate "
                        "instead of item list. Other filters still apply."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "get_task",
        "description": (
            "Fetch one task by id, plus its full audit event trail (status "
            "transitions, who triggered them, when). Use this when "
            "``get_tasks`` showed an interesting row and you need the full "
            "result_text / error_message / history."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Numeric id from ``get_tasks``.",
                },
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "tasks_summary",
        "description": (
            "Per-agent breakdown of how many tasks are in each status. "
            "Cheapest way to ask 'is anyone busy / is anyone stuck?'. "
            "Returns ``{summary: {agent_name: {pending, in_progress, done, "
            "failed, cancelled, total}}}``.\n\n"
            "Agents that never had a task at all are absent from the "
            "result — union with your known agent list if you want a "
            "'no tasks ever' indicator."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": "Narrow to one agent. Omit for all.",
                },
                "created_by": {
                    "type": "string",
                    "description": (
                        "Filter by creator. e.g. set this to your own agent "
                        "name to see only tasks you yourself dispatched."
                    ),
                },
                "since": {
                    "type": "string",
                    "description": "ISO 8601 lower bound on created_at.",
                },
            },
            "required": [],
        },
    },
]


# ── HTTP helpers ────────────────────────────────────────────────────────────


def _http_get(path: str, params: dict | None = None) -> tuple[bool, dict | str]:
    """GET ``TASKS_URL + path`` with optional query params.

    Returns ``(ok, payload)`` where payload is either the decoded JSON
    body (on 2xx) or an error string (on failure). 4xx responses with a
    JSON body bubble up as strings prefixed with ``"ERROR: "`` to match
    ``agent_dispatch.py``'s convention.
    """
    qs = ""
    if params:
        # Drop None / empty values so optional filters don't appear as
        # ``?agent=`` (which the server would currently treat as
        # "filter by empty string" — defensive).
        cleaned = {
            k: str(v) for k, v in params.items() if v not in (None, "", False)
        }
        if "summary_only" in (params or {}) and params["summary_only"] is True:
            cleaned["summary"] = "true"
            cleaned.pop("summary_only", None)
        if cleaned:
            qs = "?" + urllib.parse.urlencode(cleaned)
    url = TASKS_URL + path + qs

    headers: dict[str, str] = {"Accept": "application/json"}
    if TASKS_TOKEN:
        headers["X-Dispatch-Token"] = TASKS_TOKEN
    req = urllib.request.Request(url, headers=headers, method="GET")

    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            body = resp.read().decode("utf-8")
            try:
                return True, json.loads(body)
            except json.JSONDecodeError:
                return False, f"ERROR: non-JSON response from {url}"
    except urllib.error.HTTPError as e:
        body_err = e.read().decode("utf-8", errors="replace")
        try:
            j = json.loads(body_err)
            return False, f"ERROR: HTTP {e.code}: {j.get('error', body_err)}"
        except Exception:
            return False, f"ERROR: HTTP {e.code}: {body_err[:200]}"
    except urllib.error.URLError as e:
        return False, (
            f"ERROR: cannot reach tasks endpoint ({url}). "
            f"Is gateway.webhook_enabled=true in agents.json? Details: {e}"
        )
    except Exception as e:  # noqa: BLE001
        return False, f"ERROR: {type(e).__name__}: {e}"


# ── tool implementations ────────────────────────────────────────────────────
#
# Each returns a plain-text string (potentially with embedded JSON for the
# orchestrator to parse). Why text and not structured content blocks: the
# Claude SDK's MCP support has wider/cleaner handling for text payloads
# than for arbitrary content arrays, and the existing servers in this repo
# (telegram_sender, agent_dispatch) already go through text.


def _do_get_tasks(args: dict) -> str:
    summary_only = bool(args.get("summary_only", False))
    params = {
        "agent": args.get("agent"),
        "status": args.get("status"),
        "created_by": args.get("created_by"),
        "since": args.get("since"),
        "limit": args.get("limit"),
        "offset": args.get("offset"),
        "summary_only": summary_only,
    }
    ok, payload = _http_get("", params=params)
    if not ok:
        return payload  # already prefixed with ERROR

    if summary_only:
        total = payload.get("total", 0)
        by_status = payload.get("by_status", {})
        breakdown = " · ".join(
            f"{k}: {v}" for k, v in by_status.items() if v
        )
        if not breakdown:
            return f"total: {total} (no tasks matched filter)"
        return f"total: {total}\n{breakdown}"

    items = payload.get("items", [])
    if not items:
        return "no tasks matched filter"
    lines = [f"total matching: {payload.get('total', len(items))}"]
    for t in items:
        # One-line digest per task — keeps an LLM context cheap.
        # Caller can `get_task(id)` for the full body.
        bits = [
            f"#{t.get('id')}",
            t.get("status", "?"),
            t.get("agent", "?"),
            t.get("created_at", "")[:19],
            (t.get("title") or "")[:80],
        ]
        lines.append(" · ".join(bits))
    return "\n".join(lines)


def _do_get_task(args: dict) -> str:
    raw_id = args.get("task_id")
    try:
        task_id = int(raw_id)
    except (TypeError, ValueError):
        return f"ERROR: task_id must be an integer, got {raw_id!r}"

    ok, payload = _http_get(f"/{task_id}")
    if not ok:
        return payload

    task = payload.get("task") or {}
    events = payload.get("events") or []
    out = [
        f"task #{task.get('id')}: {task.get('title')}",
        f"  agent: {task.get('agent')}",
        f"  status: {task.get('status')}",
        f"  created_by: {task.get('created_by')}",
        f"  created_at: {task.get('created_at')}",
    ]
    if task.get("started_at"):
        out.append(f"  started_at: {task['started_at']}")
    if task.get("closed_at"):
        out.append(f"  closed_at: {task['closed_at']}")
    if task.get("description"):
        desc = task["description"]
        if len(desc) > 400:
            desc = desc[:399] + "…"
        out.append(f"  description: {desc}")
    if task.get("result_text"):
        rt = task["result_text"]
        if len(rt) > 800:
            rt = rt[:799] + "…"
        out.append(f"  result_text: {rt}")
    if task.get("error_message"):
        out.append(f"  error_message: {task['error_message']}")
    if events:
        out.append(f"  events ({len(events)}):")
        for e in events:
            stamp = (e.get("occurred_at") or "")[:19]
            transition = (
                f"{e.get('from_status') or '∅'}→{e.get('to_status') or '∅'}"
            )
            actor = e.get("actor") or "?"
            out.append(f"    {stamp} {e.get('event_type')} {transition} by {actor}")
    return "\n".join(out)


def _do_tasks_summary(args: dict) -> str:
    params = {
        "agent": args.get("agent"),
        "created_by": args.get("created_by"),
        "since": args.get("since"),
    }
    ok, payload = _http_get("/summary", params=params)
    if not ok:
        return payload

    summary = payload.get("summary") or {}
    if not summary:
        return "no tasks matched filter"

    lines: list[str] = []
    # Order agents by total descending so the busiest ones float up.
    for name, bucket in sorted(
        summary.items(), key=lambda kv: -int(kv[1].get("total", 0))
    ):
        total = bucket.get("total", 0)
        non_zero = " · ".join(
            f"{k}: {v}" for k, v in bucket.items() if k != "total" and v
        )
        suffix = f" · {non_zero}" if non_zero else ""
        lines.append(f"{name} · total: {total}{suffix}")
    return "\n".join(lines)


# ── JSON-RPC plumbing (mirrors agent_dispatch.py) ───────────────────────────


def _write(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    sys.stdout.buffer.write(line.encode("utf-8"))
    sys.stdout.buffer.flush()


def _respond(msg_id, result) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id, code: int, message: str) -> None:
    _write(
        {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
    )


def _dispatch_jsonrpc(msg: dict) -> None:
    method: str = msg.get("method", "")
    msg_id = msg.get("id")
    params: dict = msg.get("params") or {}

    if method == "initialize":
        _respond(
            msg_id,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "task-queue", "version": "1.0.0"},
            },
        )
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
        handler = {
            "get_tasks": _do_get_tasks,
            "get_task": _do_get_task,
            "tasks_summary": _do_tasks_summary,
        }.get(name)
        if handler is None:
            _error(msg_id, -32601, f"Unknown tool: {name}")
            return
        text = handler(args)
        is_err = text.startswith("ERROR")
        _respond(
            msg_id,
            {
                "content": [{"type": "text", "text": text}],
                "isError": is_err,
            },
        )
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
