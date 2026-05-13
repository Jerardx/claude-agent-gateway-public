"""HTTP layer for the ClaudeAgent gateway.

One aiohttp server, bound to ``127.0.0.1`` only, serving:

* ``/api/tasks/*``     — public REST for Mini App (initData-authenticated)
* ``/api/agents``      — list of registered agents
* ``/internal/dispatch`` — bridge for stdio MCP subprocesses (was
  ``runner/dispatch_server.py``)
* ``/healthz``         — liveness probe

Public routes go through :mod:`api.auth` (Telegram WebApp ``initData`` HMAC).
``/internal/*`` is implicitly trusted because the bind is localhost — but
also accepts an optional ``X-Dispatch-Token`` header for defence in depth.
"""

from claude_agent.api.server import start_api_server, stop_api_server

__all__ = ["start_api_server", "stop_api_server"]
