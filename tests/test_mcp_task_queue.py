"""Smoke test for the ``task_queue`` MCP stdio server.

Spawn the script as a subprocess (the same way Claude SDK would),
speak JSON-RPC over stdin/stdout, and verify:

* ``tools/list`` returns the three documented tools with valid schemas;
* ``tools/call get_tasks`` against a stubbed HTTP backend returns the
  expected text.

We don't talk to the real gateway — the test stands up a tiny aiohttp
app on a free local port, points ``TASKS_URL`` at it, and asserts the
subprocess hits the right route with the right params.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from aiohttp import web

_SERVER_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "claude_agent"
    / "mcp_servers"
    / "task_queue.py"
)


@pytest.fixture
async def stub_tasks_api():
    """Tiny aiohttp app that records GET hits and returns canned JSON.

    Yields ``(url_base, request_log)`` — request_log is a list mutated
    in place each time a route is hit.
    """
    request_log: list[dict] = []

    async def list_handler(request: web.Request) -> web.Response:
        request_log.append(
            {"path": "/internal/tasks", "query": dict(request.query)}
        )
        if request.query.get("summary") == "true":
            return web.json_response(
                {"total": 5, "by_status": {"pending": 2, "in_progress": 3}}
            )
        return web.json_response(
            {
                "items": [
                    {
                        "id": 7,
                        "title": "stub task",
                        "status": "pending",
                        "agent": "kyle_research",
                        "created_at": "2026-05-14T03:00:00+00:00",
                    }
                ],
                "total": 1,
                "limit": 20,
                "offset": 0,
            }
        )

    async def summary_handler(request: web.Request) -> web.Response:
        request_log.append(
            {"path": "/internal/tasks/summary", "query": dict(request.query)}
        )
        return web.json_response(
            {
                "summary": {
                    "kyle_research": {
                        "pending": 1,
                        "in_progress": 1,
                        "done": 2,
                        "failed": 0,
                        "cancelled": 0,
                        "total": 4,
                    }
                },
                "generated_at": "2026-05-14T03:00:00+00:00",
            }
        )

    app = web.Application()
    app.router.add_get("/internal/tasks", list_handler)
    app.router.add_get("/internal/tasks/summary", summary_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="127.0.0.1", port=0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/internal/tasks", request_log
    finally:
        await runner.cleanup()


def _spawn(env: dict[str, str]) -> subprocess.Popen:
    """Start the MCP server with the given env, ready for JSON-RPC.

    Inherits ``os.environ`` so Windows can find ``SYSTEMROOT`` /
    ``PATH`` — without those, Winsock fails to init (``WinError
    10106``) and the urllib request inside the subprocess can't open
    a socket at all.
    """
    child_env = {**os.environ, **env, "PYTHONUNBUFFERED": "1"}
    return subprocess.Popen(
        [sys.executable, str(_SERVER_SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env,
        text=True,
        encoding="utf-8",
    )


def _rpc_blocking(proc: subprocess.Popen, method: str, params: dict | None, msg_id) -> dict:
    """Send one JSON-RPC request, read one response. Both newline-framed.

    SYNCHRONOUS — must be wrapped in ``asyncio.to_thread`` from async
    tests so the running event loop isn't blocked while the MCP server
    is making an outbound HTTP call back to our aiohttp stub.
    """
    req = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        req["params"] = params
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    deadline = time.time() + 10.0
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("id") == msg_id or obj.get("method") == method:
            return obj
    raise RuntimeError(f"no JSON-RPC reply for {method!r} within 10s")


async def _rpc(
    proc: subprocess.Popen, method: str, params: dict | None = None, msg_id: int = 1
) -> dict:
    """Async wrapper around ``_rpc_blocking`` — frees the loop so the
    in-process aiohttp stub can answer the subprocess' HTTP call."""
    return await asyncio.to_thread(_rpc_blocking, proc, method, params, msg_id)


async def test_tools_list_advertises_three_tools(stub_tasks_api):
    url, _ = stub_tasks_api
    proc = _spawn({"TASKS_URL": url})
    try:
        await _rpc(proc, "initialize", {})
        reply = await _rpc(proc, "tools/list", {}, msg_id=2)
        tool_names = {t["name"] for t in reply["result"]["tools"]}
        assert tool_names == {"get_tasks", "get_task", "tasks_summary"}
        # Schemas must be valid JSONSchema objects (smoke-only: ``type``
        # is ``object`` and ``properties`` exists).
        for t in reply["result"]["tools"]:
            assert t["inputSchema"]["type"] == "object"
            assert "properties" in t["inputSchema"]
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=5)


async def test_get_tasks_hits_listing_endpoint(stub_tasks_api):
    url, log = stub_tasks_api
    proc = _spawn({"TASKS_URL": url})
    try:
        await _rpc(proc, "initialize", {})
        reply = await _rpc(
            proc,
            "tools/call",
            {"name": "get_tasks", "arguments": {"agent": "kyle_research"}},
            msg_id=2,
        )
        text = reply["result"]["content"][0]["text"]
        assert "stub task" in text
        assert reply["result"].get("isError") is False
        # Subprocess should have hit /internal/tasks with our filter.
        assert any(
            r["path"] == "/internal/tasks"
            and r["query"].get("agent") == "kyle_research"
            for r in log
        ), log
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=5)


async def test_get_tasks_summary_only_uses_summary_param(stub_tasks_api):
    url, log = stub_tasks_api
    proc = _spawn({"TASKS_URL": url})
    try:
        await _rpc(proc, "initialize", {})
        reply = await _rpc(
            proc,
            "tools/call",
            {
                "name": "get_tasks",
                "arguments": {"summary_only": True, "agent": "kyle_research"},
            },
            msg_id=2,
        )
        text = reply["result"]["content"][0]["text"]
        # Stub returns total=5 pending=2 in_progress=3 in summary mode.
        assert "total: 5" in text
        assert "pending: 2" in text
        assert "in_progress: 3" in text
        # The MCP server must rename summary_only → summary=true on the wire.
        summary_calls = [
            r for r in log
            if r["path"] == "/internal/tasks"
            and r["query"].get("summary") == "true"
        ]
        assert summary_calls, log
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=5)


async def test_tasks_summary_hits_summary_endpoint(stub_tasks_api):
    url, log = stub_tasks_api
    proc = _spawn({"TASKS_URL": url})
    try:
        await _rpc(proc, "initialize", {})
        reply = await _rpc(
            proc,
            "tools/call",
            {"name": "tasks_summary", "arguments": {}},
            msg_id=2,
        )
        text = reply["result"]["content"][0]["text"]
        assert "kyle_research" in text
        assert "total: 4" in text
        assert any(
            r["path"] == "/internal/tasks/summary" for r in log
        ), log
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=5)
