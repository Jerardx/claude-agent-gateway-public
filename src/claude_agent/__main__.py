from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from claude_agent.bot.app import run_agent
from claude_agent.logging_setup import configure_logging, get_logger
from claude_agent.memory.cold import ColdMemory
from claude_agent.memory.compress import archive_cold, rotate_warm_to_cold, trim_hot_to_warm
from claude_agent.memory.hot import HotMemory
from claude_agent.memory.warm import WarmMemory
from claude_agent.api import start_api_server, stop_api_server
from claude_agent.runner.dispatch_handler import set_task_service
from claude_agent.runner.sessions import SessionStore
from claude_agent.settings import PROJECT_ROOT, load_settings
from claude_agent.tasks.notify import notify_terminal
from claude_agent.tasks.service import TaskService
from claude_agent.tasks.store import TaskStore


_LOCK_PATH = PROJECT_ROOT / "data" / ".gateway.lock"


def _process_alive(pid: int) -> bool:
    """Cross-platform check whether a PID is still running.

    Windows has no `os.kill(pid, 0)` semantics — that call raises WinError 87.
    Use kernel32.OpenProcess via ctypes instead. On POSIX, fall back to
    `os.kill(pid, 0)`.
    """
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        STILL_ACTIVE = 259
        exit_code = ctypes.c_ulong(0)
        try:
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return True
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True


def _acquire_single_instance_lock() -> bool:
    """Return True if this process is the unique gateway instance.

    On Windows we get spurious second processes when libraries re-launch
    `python -m claude_agent` against PATH instead of `sys.executable`. The
    second instance steals half of Telegram's getUpdates traffic, which is
    why messages sometimes "disappeared". A simple PID-file lock kills the
    duplicate cleanly.
    """
    _LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)

    if _LOCK_PATH.exists():
        try:
            old_pid = int(_LOCK_PATH.read_text().strip() or "0")
        except (ValueError, OSError):
            old_pid = 0
        if old_pid and old_pid != os.getpid() and _process_alive(old_pid):
            return False
        try:
            _LOCK_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    try:
        fd = os.open(_LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
    finally:
        os.close(fd)
    return True


def _release_single_instance_lock() -> None:
    try:
        if _LOCK_PATH.exists():
            try:
                pid = int(_LOCK_PATH.read_text().strip() or "0")
            except (ValueError, OSError):
                pid = 0
            if pid == os.getpid():
                _LOCK_PATH.unlink(missing_ok=True)
    except OSError:
        pass


async def _safe_run(name: str, coro_factory) -> None:
    log = get_logger(f"scheduler.{name}")
    try:
        await coro_factory()
    except Exception as e:  # noqa: BLE001
        log.warning("scheduled_job_failed", error=str(e))


async def _run() -> int:
    settings = load_settings()
    configure_logging(settings.log_level)
    log = get_logger("claude_agent")

    enabled = settings.enabled_agents()
    if not enabled:
        log.warning("no agents enabled — edit config/agents.toml")
        return 0

    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "media").mkdir(exist_ok=True)

    session_store = SessionStore(data_dir / "gateway.db")
    await session_store.init()

    # Task queue lives in the same gateway.db. The service wires the
    # terminal-callback to a Telegram notifier; the dispatch handler picks
    # the service up via set_task_service so each dispatch creates a task.
    task_store = TaskStore(data_dir / "gateway.db")
    await task_store.init()
    task_service = TaskService(task_store, on_terminal=notify_terminal)
    set_task_service(task_service)

    # Recover from a previous gateway run.
    # In-memory state — chat queues, the asyncio loop, all the workers —
    # died with the previous process. Anything left in `in_progress` or
    # `pending` is orphaned: no one will pick it up. Use the right terminal
    # state for each:
    #   * in_progress → failed (the run was interrupted mid-flight)
    #   * pending     → cancelled (the run never started)
    # Operator can re-create what they actually still want.
    from claude_agent.tasks.models import TaskStatus as _TS  # local import — avoid top-level cycle risk

    recovered_failed = 0
    for t in await task_store.list(status=_TS.IN_PROGRESS, limit=10000):
        if t.id is None:
            continue
        try:
            await task_service.mark_failed(
                t.id,
                error_message="gateway restarted; previous run was interrupted",
                actor="recovery",
            )
            recovered_failed += 1
        except (LookupError, ValueError):
            pass

    recovered_cancelled = 0
    for t in await task_store.list(status=_TS.PENDING, limit=10000):
        if t.id is None:
            continue
        try:
            await task_service.cancel(t.id, actor="recovery")
            recovered_cancelled += 1
        except (LookupError, ValueError):
            pass

    if recovered_failed or recovered_cancelled:
        log.info(
            "orphaned_tasks_recovered",
            failed=recovered_failed,
            cancelled=recovered_cancelled,
        )

    scheduler = AsyncIOScheduler(timezone="UTC")
    for name, cfg in enabled.items():
        warm = WarmMemory(Path(cfg.workspace))
        hot = HotMemory(
            Path(cfg.workspace),
            snippet_chars=cfg.hot_snippet_chars,
            max_bytes=cfg.hot_max_bytes,
            warm=warm,
        )
        cold = ColdMemory(Path(cfg.workspace))
        await hot.init()
        await warm.init()
        await cold.init()

        scheduler.add_job(
            _safe_run,
            CronTrigger(hour=5, minute=0),
            args=[f"trim_hot.{name}", lambda h=hot, w=warm: trim_hot_to_warm(h, w)],
            id=f"trim-hot-{name}",
            replace_existing=True,
        )
        scheduler.add_job(
            _safe_run,
            CronTrigger(hour=4, minute=30),
            args=[f"rotate_warm.{name}", lambda w=warm, c=cold: rotate_warm_to_cold(w, c)],
            id=f"rotate-warm-{name}",
            replace_existing=True,
        )
        scheduler.add_job(
            _safe_run,
            CronTrigger(hour=21, minute=0),
            args=[f"archive_cold.{name}", lambda c=cold: archive_cold(c)],
            id=f"archive-cold-{name}",
            replace_existing=True,
        )

    # Reap stalled in-progress tasks once a minute (timeout sweeper).
    scheduler.add_job(
        _safe_run,
        CronTrigger(minute="*"),
        args=["task_reap_stalled", lambda svc=task_service: svc.reap_stalled()],
        id="task-reap-stalled",
        replace_existing=True,
    )

    scheduler.start()

    # Start the localhost HTTP server: /internal/dispatch for stdio MCP
    # subprocesses, /api/* for Mini App, /healthz for liveness.
    # Picks the first enabled agent's bot_token as the WebApp HMAC key —
    # Mini App is meant to be opened through ONE primary bot, and the same
    # token validates initData from all of them in our setup.
    primary_bot_token = ""
    for _name, _cfg in enabled.items():
        try:
            primary_bot_token = _cfg.resolve_token()
            break
        except Exception:  # noqa: BLE001
            continue
    api_runner = await start_api_server(
        settings.gateway,
        task_service=task_service,
        webapp_bot_token=primary_bot_token,
    )

    log.info("starting", agents=list(enabled.keys()))

    tasks: list[asyncio.Task] = []
    for name, cfg in enabled.items():
        try:
            cfg.resolve_token()
        except (ValueError, FileNotFoundError) as e:
            log.error("agent_skipped_no_token", agent=name, reason=str(e))
            continue
        tasks.append(
            asyncio.create_task(
                run_agent(name, cfg, settings, session_store),
                name=f"agent-{name}",
            )
        )

    if not tasks:
        log.warning("no agents could start — check tokens and config")
        scheduler.shutdown(wait=False)
        await stop_api_server(api_runner)
        return 0
    try:
        await asyncio.gather(*tasks)
    except KeyboardInterrupt:
        log.info("shutting_down")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        scheduler.shutdown(wait=False)
        await stop_api_server(api_runner)
    return 0


def main() -> None:
    if not _acquire_single_instance_lock():
        print(
            "ClaudeAgent is already running (lock at "
            f"{_LOCK_PATH}). Exiting.",
            file=sys.stderr,
        )
        sys.exit(0)
    try:
        sys.exit(asyncio.run(_run()))
    except KeyboardInterrupt:
        sys.exit(0)
    finally:
        _release_single_instance_lock()


if __name__ == "__main__":
    main()
