# claude-agent-gateway

Telegram-шлюз для автономных агентов на базе [Claude Code SDK](https://docs.anthropic.com/en/docs/claude-code). Каждый агент — отдельный Telegram-бот с независимой памятью (HOT / WARM / COLD markdown-файлы), per-agent workspace и расширяемым набором MCP-серверов.

Подробная документация: открой [`docs/index.html`](docs/index.html) в браузере.

---

## Что внутри

- **Multi-agent** — N ботов в одном процессе, каждый под своим Telegram-токеном
- **Inter-agent dispatch** — MCP-инструмент `dispatch_to_agent` через localhost HTTP-мост; агенты передают задачи друг другу
- **Persistent task queue** — SQLite, lifecycle `pending → in_progress → done`, audit trail, REST API
- **Голосовые** → текст (ElevenLabs Scribe v2)
- **Память** — трёхуровневая (`data/memory/{hot,warm,cold}.md`), LLM-сжатие HOT→WARM через Claude Sonnet
- **MCP-серверы** — встроенные `telegram_sender` (отправка файлов) и `agent_dispatch` (межагентная связь)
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
    "allowlist_group_ids": [],
    "webhook_enabled": true,
    "webhook_port": 9090
  },
  "agents": {
    "my-agent": {
      "enabled": true,
      "telegram_bot_token": "1234567890:AA...",
      "workspace": "workspaces/my-agent",
      "model": "claude-sonnet-4-6",
      "agent_names": ["my_agent_bot"],
      "permission_mode": "acceptEdits",
      "mcp_servers": ["telegram_sender", "agent_dispatch"]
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
| `/status` | Сессия, размер HOT/WARM/COLD, активный ход — **по всем зарегистрированным агентам** |
| `/new`, `/reset` | Новый разговор (сбросить session_id Claude) |
| `/stop` | Прервать активный ход |
| `/compact` | Жадно сжать HOT → WARM через Sonnet, потом WARM→COLD→archive |
| `/tasks` | Последние 15 задач со всех агентов + сводка нагрузки |
| `/createbot <name>` | Создать нового бота через @BotFather (нужен Bot Management Mode) |

---

## Архитектура памяти

```
HOT — data/memory/hot.md       (НЕ инлайнится; Claude читает через Read)
  • каждый ход добавляет секцию (timestamp / chat_id / source_tag + user + agent)
  • снэп до 2000 символов на сторону (настраивается через hot_snippet_chars)
  • hard cap по размеру файла (default 20 KB, hot_max_bytes в agents.json):
      на каждом append если файл > cap → самые старые секции мгновенно
      эвакуируются в WARM (механическое сжатие, без LLM)
  • 05:00 UTC: записи >24ч → WARM (LLM-сжатие через Sonnet, fallback на механику)

WARM — data/memory/warm.md     (НЕ инлайнится; Claude читает через Read)
  • однострочные факты, сгруппированные по датам
  • newest-first: свежие даты сверху, внутри даты — позднее время сверху
    (Claude читает сверху вниз и останавливается когда достаточно)
  • 04:30 UTC: секции >14 дней → COLD

COLD — data/memory/cold.md + data/memory/archive/YYYY-MM.md   (НЕ инлайнится)
  • архив; при росте cold.md >5KB переезжает в помесячный архив
  • 21:00 UTC: ротация
```

> С точки зрения токенов: в каждый turn агента не инжектится **никакая**
> память. Per-agent `CLAUDE.md` только перечисляет файлы текстом —
> «`hot.md` это последние 24ч, открой через `Read` если нужно прошлое».
> Внутри одной сессии непрерывность диалога даёт SDK session resume
> (`resume_session_id` в `gateway.db`); файлы памяти нужны только для
> retrospect'а за пределами текущей сессии и после рестартов gateway.

---

## Структура проекта

```
claude-agent-gateway/
├── src/claude_agent/              — код gateway
│   ├── bot/                       — aiogram handlers, render, sender, processor
│   ├── memory/                    — HOT/WARM/COLD + LLM-сжатие
│   ├── runner/                    — Claude SDK invocation, очереди, dispatch, registry
│   ├── tasks/                     — persistent task queue (SQLite + service)
│   ├── api/                       — aiohttp HTTP-сервер (/api/* + /internal/*)
│   │   ├── server.py              — единый сервер на 127.0.0.1
│   │   ├── auth.py                — Telegram WebApp initData HMAC
│   │   ├── schemas.py             — Pydantic request/response
│   │   └── routes/                — tasks, agents, dispatch, health
│   ├── mcp_servers/               — telegram_sender + agent_dispatch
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

**`telegram_sender`** (`src/claude_agent/mcp_servers/telegram_sender.py`) — инструмент `telegram_send_file(path, chat_id, thread_id, caption)`. Отправка файлов напрямую без вспомогательных скриптов. Bot token подставляется автоматически.

**`agent_dispatch`** (`src/claude_agent/mcp_servers/agent_dispatch.py`) — инструмент `dispatch_to_agent(agent, message, chat_id, thread_id)`. Передача задач другому агенту в том же gateway через localhost HTTP-мост на `/internal/dispatch`. Требует `gateway.webhook_enabled: true`.

Подключение в `agents.json`:

```json
"mcp_servers": ["telegram_sender", "agent_dispatch"]
```

Добавить свой сервер — зарегистрировать в `src/claude_agent/tools/mcp_setup.py` (словарь `_REGISTRY`), потом ссылаться на него по имени.

---

## HTTP API

Локальный aiohttp-сервер на `127.0.0.1:9090` (порт в `gateway.webhook_port`). Поднимается если `gateway.webhook_enabled: true`.

| Метод + путь | Описание | Auth |
|---|---|---|
| `GET /healthz` | Список зарегистрированных агентов | — |
| `POST /internal/dispatch` | Bridge для MCP-серверов | `X-Dispatch-Token` (опционально) |
| `GET /api/agents` | Список агентов | Telegram WebApp initData |
| `GET /api/tasks` | Список задач с фильтрами | Telegram WebApp initData |
| `POST /api/tasks` | Создать + диспатчить | Telegram WebApp initData |
| `GET /api/tasks/{id}` | Детали + audit trail | Telegram WebApp initData |
| `PATCH /api/tasks/{id}` | Изменить статус (cancel) | Telegram WebApp initData |

`/api/*` валидируют Telegram WebApp `initData` — Mini App шлёт его в заголовке `X-Telegram-Init-Data`. Без валидного initData — `401 Unauthorized`.

Для разработки Mini App с локального ПК нужен HTTPS-туннель — `cloudflared tunnel --url localhost:9090` или `ngrok http 9090`.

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
