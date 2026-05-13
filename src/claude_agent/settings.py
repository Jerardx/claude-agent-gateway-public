from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _strip_doc_keys(obj: Any) -> Any:
    """Recursively drop keys starting with `_` from nested dicts.

    Used so JSON configs can carry inline `_doc` / `_comment` keys without
    pydantic complaining about extra fields.
    """
    if isinstance(obj, dict):
        return {
            k: _strip_doc_keys(v)
            for k, v in obj.items()
            if not (isinstance(k, str) and k.startswith("_"))
        }
    if isinstance(obj, list):
        return [_strip_doc_keys(v) for v in obj]
    return obj


class GatewaySection(BaseModel):
    allowlist_user_ids: list[int] = Field(default_factory=list)
    allowlist_group_ids: list[int] = Field(default_factory=list)
    webhook_enabled: bool = False
    webhook_port: int = 9090
    webhook_token: str | None = None


class AgentConfig(BaseModel):
    enabled: bool = True
    telegram_bot_token: str | None = None
    telegram_bot_token_file: str | None = None
    workspace: str
    model: str = "claude-sonnet-4-6"
    timeout_sec: int = 300
    streaming_mode_private: str = "progress"
    streaming_mode_group: str = "off"
    system_reminder_private: str = ""
    system_reminder_group: str = ""
    agent_names: list[str] = Field(default_factory=list)
    topic_routing: dict[str, list[str]] = Field(default_factory=dict)
    mcp_servers: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)

    # If True (default): in groups, the bot only reacts to messages that
    # @mention it, are replies to its own messages, or text_mention it.
    # If False: the bot processes EVERY message from allowlisted users in
    # allowlisted groups — useful for a private/family group where you
    # want all conversation to be visible to the agent.
    group_require_mention: bool = True

    # If True: automatically send any files written by the agent (via Write tool)
    # to the user as Telegram documents after each turn. Default False — files
    # are created in the workspace but NOT sent unless the user asks for them.
    auto_send_written_files: bool = False

    # If True: bot replies with the recognised transcript in italics
    # (`🎤 (rus): ...`) before its actual response. Useful for verifying
    # ASR accuracy. Default False — straight to the answer.
    voice_show_transcript: bool = False

    # Claude Code SDK permission policy for this agent.
    #   "default"           — ask user every time (headless mode → fails)
    #   "acceptEdits"       — auto-approve Edit/Write/MultiEdit; ask for Bash/etc.
    #   "bypassPermissions" — like --dangerously-skip-permissions (no prompts at all)
    # Whitelisting specific tools via allowed_tools is safer than full bypass.
    permission_mode: str = "acceptEdits"
    allowed_tools: list[str] = Field(default_factory=list)
    disallowed_tools: list[str] = Field(default_factory=list)

    # Per-agent allowlist overrides. If None — inherit gateway.allowlist_*.
    # Empty list [] means "this agent is NOT accessible from any user/group"
    # (useful to temporarily isolate an agent without disabling it entirely).
    allowlist_user_ids: list[int] | None = None
    allowlist_group_ids: list[int] | None = None

    # HOT memory snippet cap: max chars per side (user_text / agent_text)
    # stored in `data/memory/hot.md`. HOT is @-included into the agent's
    # CLAUDE.md, so big snippets bloat startup context. 2000 covers ~95%
    # of real messages without ballooning the budget. Lower for chatty
    # agents, raise for ones with long structured answers.
    hot_snippet_chars: int = 2000

    # HOT memory hard cap on file size. Once hot.md exceeds this, the oldest
    # entries are evicted on append and pushed to warm.md via mechanical
    # truncation. Keeps startup-context predictable on chatty days — without
    # this, hot.md grows unbounded until the 05:00 UTC trim runs.
    # 20 KB ≈ 5-15 entries depending on length. Lower bound is 4 KB.
    hot_max_bytes: int = 20 * 1024

    # Subset of allowlist_group_ids that are "open" — i.e. the bot reacts to
    # ANY user in those chats, not just allowlisted ones. Use for public
    # groups where you can't enumerate everyone. Two safety overrides apply
    # automatically in open groups:
    #   1) chat must still be in allowlist_group_ids (or gateway-level
    #      group allowlist if per-agent is None)
    #   2) @-mention is FORCED required, even if group_require_mention=False
    #      globally — prevents the bot from spamming on every message in a
    #      400-person chat.
    open_group_ids: list[int] = Field(default_factory=list)

    @field_validator("workspace")
    @classmethod
    def _expand_workspace(cls, v: str) -> str:
        path = Path(v).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return str(path.resolve())

    def resolve_token(self) -> str:
        if self.telegram_bot_token:
            return self.telegram_bot_token.strip()
        if self.telegram_bot_token_file:
            path = Path(self.telegram_bot_token_file).expanduser()
            if not path.is_absolute():
                path = PROJECT_ROOT / path
            if not path.exists():
                raise FileNotFoundError(
                    f"telegram_bot_token_file does not exist: {path}"
                )
            return path.read_text(encoding="utf-8").strip()
        raise ValueError("agent has no telegram_bot_token or telegram_bot_token_file")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Claude is invoked via the installed Claude Code CLI (subscription auth).
    # No API key is read here. If a user really wants to override, they can
    # export ANTHROPIC_API_KEY in their shell environment and the SDK will
    # pick it up directly.
    elevenlabs_api_key: str = ""
    log_level: str = "INFO"
    agents_config: str = str(PROJECT_ROOT / "config" / "agents.json")

    gateway: GatewaySection = Field(default_factory=GatewaySection)
    agents: dict[str, AgentConfig] = Field(default_factory=dict)

    def load_agents(self) -> None:
        path = Path(self.agents_config)
        if not path.exists():
            return
        with path.open("r", encoding="utf-8") as f:
            data: dict[str, Any] = json.load(f)
        data = _strip_doc_keys(data)
        if "gateway" in data:
            self.gateway = GatewaySection(**data["gateway"])
        agent_block = data.get("agents", {}) or {}
        self.agents = {name: AgentConfig(**cfg) for name, cfg in agent_block.items()}

    def enabled_agents(self) -> dict[str, AgentConfig]:
        return {name: cfg for name, cfg in self.agents.items() if cfg.enabled}


def load_settings() -> Settings:
    s = Settings()
    s.load_agents()
    return s
