# claude-agent-gateway

Telegram-шлюз для автономных агентов на базе [Claude Code SDK](https://docs.anthropic.com/en/docs/claude-code). Каждый агент — отдельный Telegram-бот с независимой памятью (HOT / WARM / COLD markdown-файлы), per-agent workspace и расширяемым набором MCP-серверов.

Подробная документация: открой [`docs/index.html`](docs/index.html) в браузере.

---

## Что внутри

- **Multi-agent** — N ботов в одном процессе, каждый под своим Telegram-токеном
- **Голосовые** → текст (ElevenLabs Scribe v2)
- **Память** — трёхуровневая (`data/memory/{hot,warm,cold}.md`), LLM-сжатие HOT→WARM через Claude Sonnet
- **MCP-серверы** — встроенный `telegram_sender` для отправки файлов агентом
- **Streaming progress** — пока агент думает, бот редактирует placeholder с tool calls / todos / subagents
- **`/createbot <name>`** — создание новых агентов прямо из чата через Telegram Bot Management API
- **Browser automation** — глобальный `playwright` CLI: codegen, screenshot, скрипты под формы/регистрации/SPA

---

## Требования

| | Минимум | Где взять |
|---|---|---|
| Python | **3.11+** | https://python.org/downloads |
| Node.js | **18+** | https://nodejs.org/ или `brew install node` |
| Claude Code CLI | latest | `npm install -g @anthropic-ai/claude-code`, потом `claude login` |
| Telegram Bot | один или больше | [@BotFather](https://t.me/BotFather) → `/newbot` |
| ElevenLabs API key | опционально | https://elevenlabs.io (только для голосовых) |
| HikerAPI key | опционально | https://hikerapi.com (только для Instagram-агента) |

> **Anthropic API key НЕ нужен.** Gateway вызывает Claude через установленный Claude Code CLI, который залогинен под вашей подпиской.

---

## Установка

### Windows

```cmd
git clone https://github.com/<your-user>/claude-agent-gateway.git
cd claude-agent-gateway
install.bat
```

### macOS

```bash
git clone https://github.com/<your-user>/claude-agent-gateway.git
cd claude-agent-gateway
chmod +x install.command
open install.command
```

При первом запуске macOS может ругнуться на «непроверенного разработчика» — правый клик на `install.command` → **Open** → подтвердить. Дальше двойной клик работает.

### Что делает installer

1. Создаёт структуру `data/{memory,logs,media,inbox,instagram}`
2. Копирует `.env` и `config/agents.json` из `*.example` (если их ещё нет)
3. Проверяет Python 3.11+, Node 18+, наличие `claude` CLI
4. Создаёт `.venv`, ставит зависимости (`uv pip install -e .`)
5. Ставит `playwright` глобально + Chromium
6. На macOS дополнительно выставляет executable bit остальным `.command` файлам

---

## Настройка

### 1. `.env` — глобальные ключи

Открой `.env` (создан установщиком из `.env.example`) и заполни:

```env
ELEVENLABS_API_KEY=sk_...      # для голосовых
HIKERAPI_KEY=...               # только если используешь Instagram-агента
LOG_LEVEL=INFO
```

### 2. `config/agents.json` — агенты и боты

Открой `config/agents.json` (создан из `agents.json.example`). Главное — bot token и свой Telegram user ID:

```json
{
  "gateway": {
    "allowlist_user_ids": [123456789],
    "allowlist_group_ids": []
  },
  "agents": {
    "my-agent": {
      "enabled": true,
      "telegram_bot_token": "1234567890:AA...",
      "workspace": "workspaces/my-agent",
      "model": "claude-sonnet-4-6",
      "agent_names": ["my_agent_bot"],
      "permission_mode": "acceptEdits",
      "mcp_servers": ["telegram_sender"]
    }
  }
}
```

**Получить свой Telegram user ID:** напиши [@userinfobot](https://t.me/userinfobot).

**Альтернатива** — токен в отдельном файле (для деплоев со внешним секрет-менеджером):

```json
"telegram_bot_token_file": "config/my-agent-token"
```

Файлы `config/*-token` исключены `.gitignore`.

### 3. Workspace агента

Если в конфиге `"workspace": "workspaces/my-agent"` — создай папку и положи туда `CLAUDE.md` с identity агента. Образец — `workspaces/amazon/CLAUDE.md` (если он есть в репозитории).

Каждый workspace получает свою `data/{memory,inbox}/` автоматически при первом запуске.

---

## Запуск

### Windows

```cmd
start.bat
```

### macOS

```bash
open start.command
```

Бот пишет PID в `data/.gateway.lock`. Остановить — `stop.bat` / `stop.command`. Перезапустить с короткой паузой (чтобы бот успел дописать ответ) — `restart.bat` / `restart.command`.

---

## Команды бота

| | |
|---|---|
| `/start` | Приветствие |
| `/help` | Список команд |
| `/status` | Сессия, размер HOT/WARM/COLD, активный ход |
| `/new`, `/reset` | Новый разговор (сбросить session_id Claude) |
| `/stop` | Прервать активный ход |
| `/compact` | Принудительно сжать HOT → WARM через Sonnet (жадный — все записи) |
| `/createbot <name>` | Создать нового бота через @BotFather (нужен Bot Management Mode) |

---

## Архитектура памяти

```
HOT — data/memory/hot.md
  • каждый ход добавляет секцию (timestamp / chat_id / source_tag + user + agent)
  • снэп до 2000 символов на сторону (настраивается через hot_snippet_chars в agents.json)
  • @-included в CLAUDE.md → попадает в startup-context агента
  • 05:00 UTC: записи >24ч → WARM (с LLM-сжатием через Sonnet, fallback на механику)

WARM — data/memory/warm.md
  • однострочные факты, сгруппированные по датам
  • 04:30 UTC: секции >14 дней → COLD

COLD — data/memory/cold.md + data/memory/archive/YYYY-MM.md
  • архив; при росте cold.md >5KB переезжает в помесячный архив
  • 21:00 UTC: ротация
```

---

## Структура проекта

```
claude-agent-gateway/
├── src/claude_agent/              — код gateway
│   ├── bot/                       — aiogram handlers, render, sender, processor
│   ├── memory/                    — HOT/WARM/COLD + LLM-сжатие
│   ├── runner/                    — Claude Code SDK invocation, сессии
│   ├── mcp_servers/               — встроенный telegram_sender
│   └── tools/                     — реестр MCP-серверов
├── workspaces/<agent>/            — per-agent identity и data/
│   ├── CLAUDE.md                  — identity (@-includes root CLAUDE.md)
│   └── data/                      — memory, inbox (gitignored)
├── config/agents.json             — конфиг агентов (gitignored)
├── config/agents.json.example     — шаблон
├── .env                           — секреты gateway (gitignored)
├── .env.example                   — шаблон
├── data/                          — runtime: logs, gateway.db (gitignored)
├── docs/index.html                — полная HTML-документация
├── CLAUDE.md                      — общие правила для всех агентов
├── install.bat / install.command
├── start.bat   / start.command
├── stop.bat    / stop.command
├── restart.bat / restart.command
└── init-config.bat / init-config.command
```

---

## MCP-серверы

Встроенный `telegram_sender` (см. `src/claude_agent/mcp_servers/telegram_sender.py`) даёт агенту инструмент `telegram_send_file(path, chat_id, thread_id)` — отправлять файлы напрямую без вспомогательных скриптов. Bot token подставляется автоматически из конфига.

Подключение в `agents.json`:

```json
"mcp_servers": ["telegram_sender"]
```

Добавить свой сервер — зарегистрировать в `src/claude_agent/tools/mcp_setup.py` (словарь `_REGISTRY`), потом ссылаться на него по имени.

---

## Безопасность

`.gitignore` закрывает:
- `.env`, `.env.*` (кроме `.env.example`)
- `config/agents.json`, `config/*-token`, `config/*.bak*`
- Всю `data/` (память, логи, inbox, gateway.db)
- `**/secrets/`, `**/bot-token`
- Любые `*.bak`, `*.old`, `*.orig`, swap-файлы редакторов

**Никогда не коммить**:
- bot tokens из @BotFather
- API keys (ElevenLabs, HikerAPI, явный ANTHROPIC_API_KEY если используешь)
- `data/memory/*.md` — там история диалогов
- `data/inbox/*` — там файлы которые ты слал боту

GitHub push protection заблокирует пуш если распознает Telegram bot token формат — последний рубеж защиты.

---

## Лицензия

MIT (см. [`LICENSE`](LICENSE)).
