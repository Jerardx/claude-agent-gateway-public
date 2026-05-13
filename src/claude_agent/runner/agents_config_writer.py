"""Helpers to append a new agent to config/agents.json at runtime.

Used by the Bot Management flow: after the manager bot creates a new bot via
Telegram's Managed Bots API and gets a token back, we persist it as a new
agent section so the gateway can start it on next restart (or right away
via dynamic spawn).

JSON parsing is forgiving: `_doc*` keys in the source file are preserved
verbatim (they're inline comments and we don't want to wipe them).
"""
from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from claude_agent.logging_setup import get_logger

log = get_logger("runner.agents_config_writer")


def _backup_path(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return path.with_suffix(path.suffix + f".bak.{stamp}")


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False)
    tmp.write_text(text + "\n", encoding="utf-8")
    tmp.replace(path)


_CLAUDE_MD_TEMPLATE = """\
@../../CLAUDE.md

## Память агента (читай по требованию)

Файлы памяти **НЕ инлайнятся** в твой prompt автоматически — это
экономит контекст. Внутри одной сессии Claude Code сам помнит
предыдущие обмены через SDK session resume; эти файлы нужны для длинной
памяти:

- `data/memory/hot.md` — последние ~24 часа, секциями. Открывай через
  `Read` если оператор спрашивает «что мы обсуждали утром / помнишь X»,
  или если нужен контекст после рестарта gateway.
- `data/memory/warm.md` — до 14 дней сжатых однострочников.
- `data/memory/cold.md` + `data/memory/archive/*.md` — долгосрочный архив.

> Не читай эти файлы превентивно — открывай только когда вопрос явно про прошлое.

## Роль
Ты `{name}` — agent создан через `/createbot` от {creator_id}.

_Edit this file to describe the agent's specialty, tone, and tools more precisely._

## Поведение
- Отвечай по делу, без воды
- При сложных задачах сначала проясняй контекст, потом действуй
- Логируй важные решения и факты — они попадут в HOT-память
"""


async def append_agent(
    *,
    agents_config_path: Path,
    project_root: Path,
    name: str,
    bot_token: str,
    bot_username: str | None,
    creator_user_id: int,
    workspace: str | None = None,
    model: str = "claude-sonnet-4-6",
    enabled: bool = True,
) -> dict[str, Any]:
    """Add a new agent section to agents.json. Backs up the file first.

    Also creates `workspaces/<name>/CLAUDE.md` (per-agent identity that
    @-includes the root CLAUDE.md and describes memory files; memory itself
    is read on demand via the Read tool, not auto-included) plus empty
    `data/memory/` and `data/inbox/` subdirs inside the new workspace.

    Returns the newly-inserted agent block (the full effective config).
    Raises FileNotFoundError if agents.json doesn't exist.
    Raises ValueError if an agent with this name already exists.
    """
    if workspace is None:
        workspace = f"workspaces/{name}"
    return await asyncio.to_thread(
        _append_agent_sync,
        agents_config_path,
        project_root,
        name,
        bot_token,
        bot_username,
        creator_user_id,
        workspace,
        model,
        enabled,
    )


def _append_agent_sync(
    agents_config_path: Path,
    project_root: Path,
    name: str,
    bot_token: str,
    bot_username: str | None,
    creator_user_id: int,
    workspace: str,
    model: str,
    enabled: bool,
) -> dict[str, Any]:
    if not agents_config_path.exists():
        raise FileNotFoundError(f"agents.json missing at {agents_config_path}")

    text = agents_config_path.read_text(encoding="utf-8")
    data = json.loads(text)

    agents_block = data.setdefault("agents", {})
    if name in agents_block and not name.startswith("_"):
        raise ValueError(f"agent '{name}' already exists in agents.json")

    # Backup before mutating.
    backup = _backup_path(agents_config_path)
    shutil.copy2(agents_config_path, backup)
    log.info("agents_json_backup", path=str(backup))

    # Scaffold the per-agent workspace (CLAUDE.md + empty data/memory + inbox).
    ws_path = (project_root / workspace).resolve()
    try:
        (ws_path / "data" / "memory").mkdir(parents=True, exist_ok=True)
        (ws_path / "data" / "inbox").mkdir(parents=True, exist_ok=True)
        claude_md = ws_path / "CLAUDE.md"
        if not claude_md.exists():
            claude_md.write_text(
                _CLAUDE_MD_TEMPLATE.format(name=name, creator_id=creator_user_id),
                encoding="utf-8",
            )
            log.info("workspace_scaffolded", workspace=str(ws_path))
    except Exception as e:  # noqa: BLE001
        log.warning("workspace_scaffold_failed", error=str(e), workspace=str(ws_path))

    new_agent: dict[str, Any] = {
        "enabled": enabled,
        "telegram_bot_token": bot_token,
        "workspace": workspace,
        "model": model,
        "timeout_sec": 300,
        "streaming_mode_private": "progress",
        "streaming_mode_group": "progress",
        "system_reminder_private": "",
        "system_reminder_group": "",
        # Safe default: only the creator can talk to this bot, in DM only.
        # Bot is not auto-added to any group; user can extend allowlist later.
        "allowlist_user_ids": [creator_user_id],
        "allowlist_group_ids": [],
        # Open groups — public chats where the bot answers ANY user (not just
        # allowlisted). Must be a subset of allowlist_group_ids. Empty by
        # default — flip to public access only for explicitly chosen groups.
        "open_group_ids": [],
        # Safe default: in groups bot reacts only when mentioned.
        "group_require_mention": True,
        "agent_names": [bot_username] if bot_username else [],
        "topic_routing": {},
        "mcp_servers": ["telegram_sender"],
        "permission_mode": "bypassPermissions",
        "allowed_tools": [],
        "disallowed_tools": [],
        "env": {},
    }
    agents_block[name] = new_agent

    _atomic_write_json(agents_config_path, data)
    log.info(
        "agent_added_to_config",
        name=name,
        bot_username=bot_username,
        creator_user_id=creator_user_id,
    )
    return new_agent
