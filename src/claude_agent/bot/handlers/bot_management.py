"""Bot Management Mode handlers (Bot API 9.6 / aiogram 3.27+).

Provides two flows:
    /createbot <name>          — generate a Telegram deep link that prefills
                                 BotFather with a new bot's name + suggested
                                 username; the user taps "Create" in the
                                 official Telegram UI.
    Update.managed_bot         — fired when the user actually finishes the
                                 creation. We pull the token via
                                 bot.get_managed_bot_token(), append a new
                                 agent section to config/agents.json, and
                                 ping the user with the result.

The created agent uses safe defaults (creator-only allowlist, mention-required
in groups, no group access). The user can extend the allowlist by editing
config/agents.json directly.
"""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import ManagedBotUpdated, Message

from claude_agent.logging_setup import get_logger
from claude_agent.runner.agents_config_writer import append_agent
from claude_agent.settings import Settings

log = get_logger("bot.handlers.bot_management")

_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{2,30}$")


def _slug(s: str) -> str:
    """Make a string safe to use as agent_name / username suffix."""
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9_]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or f"agent_{secrets.token_hex(3)}"


async def cmd_createbot(
    message: Message,
    command: CommandObject,
    agent_name: str,
    bot: Bot,
) -> None:
    """Step 1 of bot creation: build a deep link to BotFather.

    Usage:  /createbot <agent_name>
    Example:/createbot research_helper

    The deep link prefills name and a suggested username; the user just taps
    "Create" in the Telegram UI to confirm. After that, Update.managed_bot
    arrives and the second handler does the heavy lifting.
    """
    if message.from_user is None or message.chat.type != "private":
        await message.reply(
            "Команду нужно вызывать в личном чате с ботом."
        )
        return

    args = (command.args or "").strip()
    if not args:
        await message.reply(
            "Использование: <code>/createbot &lt;имя_агента&gt;</code>\n"
            "Пример: <code>/createbot research_helper</code>",
            parse_mode="HTML",
        )
        return

    new_agent_name = _slug(args)
    if not _NAME_RE.match(new_agent_name):
        await message.reply(
            "Имя должно быть из латинских букв/цифр/подчёркиваний (3–30 символов)."
        )
        return

    me = await bot.get_me()
    if not getattr(me, "can_manage_bots", False):
        await message.reply(
            "У этого бота не включён <b>Bot Management Mode</b>. "
            "Открой @BotFather → выбери этого бота → включи опцию.",
            parse_mode="HTML",
        )
        return

    # Suggested username: <name>_<3hex>_bot — 3 random hex chars to dodge
    # username collisions in BotFather. The user can change it before tap.
    suggested_username = f"{new_agent_name}_{secrets.token_hex(2)}_bot"
    deep_link = (
        f"https://t.me/newbot/{me.username}/{suggested_username}"
        f"?name={new_agent_name.replace('_', '+')}+agent"
    )

    log.info(
        "createbot_link_generated",
        agent_name=new_agent_name,
        suggested_username=suggested_username,
        creator=message.from_user.id,
    )

    await message.reply(
        f"<b>Шаг 1/5 — создание бота</b>\n\n"
        f"Открой ссылку и нажми <b>«Создать»</b> в Telegram:\n"
        f"<a href=\"{deep_link}\">{deep_link}</a>\n\n"
        f"После этого бот <code>{suggested_username}</code> автоматически добавится "
        f"в конфиг как агент <code>{new_agent_name}</code> — я пришлю инструкцию "
        f"что делать дальше.",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def handle_managed_bot_update(
    managed: ManagedBotUpdated,
    bot: Bot,
    settings: Settings,
) -> None:
    """Step 2: user finished creation in BotFather → Telegram fires this.

    We retrieve the new bot's token, write a fresh agent section into
    config/agents.json, and notify the creator to restart the gateway.
    """
    creator = managed.user
    new_bot = managed.bot_user
    new_bot_username = new_bot.username
    creator_id = creator.id

    log.info(
        "managed_bot_received",
        new_bot_id=new_bot.id,
        new_bot_username=new_bot_username,
        creator_id=creator_id,
    )

    try:
        token = await bot.get_managed_bot_token(user_id=new_bot.id)
    except Exception as e:  # noqa: BLE001
        log.exception("get_managed_bot_token_failed", error=str(e))
        try:
            await bot.send_message(
                creator_id,
                f"Не получилось забрать токен у нового бота: {type(e).__name__}: {e}",
            )
        except Exception:  # noqa: BLE001
            pass
        return

    # Derive an agent name from the username: strip trailing _<hex>_bot if any,
    # otherwise just slugify whatever's there.
    base = new_bot_username or f"bot_{new_bot.id}"
    base = re.sub(r"_[0-9a-f]{2,8}_bot$", "", base, flags=re.IGNORECASE)
    base = re.sub(r"_bot$", "", base, flags=re.IGNORECASE) or base
    agent_name = _slug(base)

    agents_path = Path(settings.agents_config)
    project_root = agents_path.parent.parent  # config/agents.json → project root
    try:
        await append_agent(
            agents_config_path=agents_path,
            project_root=project_root,
            name=agent_name,
            bot_token=token,
            bot_username=new_bot_username,
            creator_user_id=creator_id,
        )
    except ValueError as e:
        # Name collision — try with a suffix once.
        agent_name_alt = f"{agent_name}_{secrets.token_hex(2)}"
        log.warning("agent_name_collision_retry", first=agent_name, alt=agent_name_alt, error=str(e))
        try:
            await append_agent(
                agents_config_path=agents_path,
                project_root=project_root,
                name=agent_name_alt,
                bot_token=token,
                bot_username=new_bot_username,
                creator_user_id=creator_id,
            )
            agent_name = agent_name_alt
        except Exception as e2:  # noqa: BLE001
            log.exception("agent_append_failed_after_retry", error=str(e2))
            await bot.send_message(
                creator_id,
                f"Не удалось дописать агента в config/agents.json: {e2}",
            )
            return
    except Exception as e:  # noqa: BLE001
        log.exception("agent_append_failed", error=str(e))
        await bot.send_message(
            creator_id,
            f"Не удалось дописать агента в config/agents.json: {type(e).__name__}: {e}",
        )
        return

    await bot.send_message(
        creator_id,
        f"✅ <b>Шаг 2/5 — бот создан</b>\n\n"
        f"Бот <b>@{new_bot_username}</b> добавлен в конфиг как агент "
        f"<code>{agent_name}</code>.\n"
        f"Дефолты: allowlist=[только ты, {creator_id}], в группах — только по @-mention, "
        f"доступ к группам — пуст.\n\n"
        f"<b>Что делать дальше</b> (важно, не пропускай):\n\n"
        f"<b>Шаг 3/5 — добавить бота в нужные группы</b>\n"
        f"Открой профиль <a href=\"https://t.me/{new_bot_username}\">@{new_bot_username}</a> "
        f"→ нажми <b>«Add to group»</b> → выбери чат. Без этого Telegram физически не шлёт "
        f"боту сообщения из чата.\n\n"
        f"<b>Шаг 3.5 — отключить Privacy Mode</b> (важно для групп!)\n"
        f"Открой @BotFather → <code>/setprivacy</code> → выбери "
        f"<code>@{new_bot_username}</code> → <b>Disable</b>. Без этого бот не "
        f"увидит даже @-mentions в группе (Telegram фильтрует на своей стороне).\n\n"
        f"<b>Шаг 4/5 — открыть allowlist для группы</b>\n"
        f"Если бот в группе нужен — допиши <code>chat_id</code> в "
        f"<code>allowlist_group_ids</code> у агента <code>{agent_name}</code> "
        f"в <code>config/agents.json</code>. Иначе middleware будет дропать "
        f"входящие сообщения из группы (по дефолту allowlist пуст).\n\n"
        f"<b>Шаг 5/5 — перезапустить gateway</b>\n"
        f"<code>stop.bat</code> → <code>start.bat</code> (или <code>restart.bat</code>). "
        f"Новый агент стартует и начнёт принимать сообщения.",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def build_router() -> Router:
    router = Router(name="bot_management")
    # Russian alias kept in sync with the Cyrillic command set in
    # commands.py::build_router. ignore_case lets /Создатьбота work too.
    router.message.register(
        cmd_createbot, Command("createbot", "создатьбота", ignore_case=True)
    )
    router.managed_bot.register(handle_managed_bot_update)
    return router
