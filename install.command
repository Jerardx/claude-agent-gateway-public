#!/bin/bash
# ClaudeAgent — macOS installer. Counterpart to install.bat.
# Double-click in Finder; Terminal opens and runs this script.
# First run: macOS Gatekeeper may block — right-click → Open once.

set -u
cd "$(dirname "$0")"

pause() {
  echo
  read -n 1 -s -r -p "Press any key to close..."
  echo
}

fail() {
  echo "  FAIL: $1" >&2
  pause
  exit 1
}

echo
echo "============================================================"
echo " ClaudeAgent — macOS installer"
echo "============================================================"
echo

echo "[0/8] Bootstrapping .command files and creating data directories ..."
# Mark our sibling .command launchers executable so Finder double-click works
# without the user running chmod manually for each file.
chmod +x start.command stop.command restart.command init-config.command 2>/dev/null || true
mkdir -p data/memory data/logs data/media data/inbox data/instagram
echo "  OK: data/ structure ready; .command launchers marked executable"
echo

if [ ! -f .env ]; then
  if [ -f .env.example ]; then
    cp .env.example .env
    echo "  Created .env from .env.example"
  else
    cat > .env <<'EOF'
# ClaudeAgent .env (auto-generated fallback)
# Claude is invoked via the installed Claude Code CLI subscription —
# no ANTHROPIC_API_KEY needed here.

ELEVENLABS_API_KEY=
HIKERAPI_KEY=
LOG_LEVEL=INFO
EOF
    echo "  Created .env from built-in defaults (.env.example was missing)"
  fi
else
  echo "  .env already exists — leaving as-is"
fi

if [ ! -f config/agents.json ]; then
  if [ -f config/agents.json.example ]; then
    cp config/agents.json.example config/agents.json
    echo "  Created config/agents.json from example"
  else
    echo "  WARN: config/agents.json.example is missing — cannot create agents.json"
  fi
else
  echo "  config/agents.json already exists — leaving as-is"
fi

echo
echo "[1/8] Checking Python 3.11+ ..."
PYTHON_BIN=""
for cand in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    ver=$("$cand" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)
    case "$ver" in
      3.11|3.12|3.13|3.14|3.15)
        PYTHON_BIN="$cand"
        break
        ;;
    esac
  fi
done
[ -n "$PYTHON_BIN" ] || fail "Python 3.11+ required. Install from https://python.org or 'brew install python@3.12'"
echo "  OK: $($PYTHON_BIN --version)"

echo
echo "[2/8] Checking Node.js 18+ (required for Playwright MCP) ..."
if ! command -v node >/dev/null 2>&1; then
  fail "Node.js 18+ required. Install: brew install node  (or https://nodejs.org/)"
fi
node_major=$(node -p 'process.versions.node.split(".")[0]')
[ "$node_major" -ge 18 ] || fail "Node $node_major detected, need 18+. Upgrade: brew upgrade node"
echo "  OK: Node $(node --version)"

echo
echo "[3/8] Checking Claude Code CLI (REQUIRED) ..."
if ! command -v claude >/dev/null 2>&1; then
  echo "  FAIL: 'claude' CLI not in PATH."
  echo
  echo "  ClaudeAgent uses your Claude Code CLI subscription auth — there is"
  echo "  no API key in .env. Install the CLI and log in:"
  echo "    npm install -g @anthropic-ai/claude-code"
  echo "    claude login"
  pause
  exit 1
fi
echo "  OK: $(claude --version)"

echo
echo "[4/8] Creating Python virtualenv (.venv) ..."
if [ ! -d .venv ]; then
  "$PYTHON_BIN" -m venv .venv
  echo "  Created .venv"
else
  echo "  .venv already exists"
fi
# shellcheck disable=SC1091
source .venv/bin/activate

echo
echo "[5/8] Installing Python packages ..."
python -m pip install --upgrade pip uv >/dev/null
if ! uv pip install -e .; then
  fail "pip install failed"
fi
echo "  OK"

echo
echo "[6/8] Installing Playwright CLI (npm global) ..."
if npm install -g playwright >/dev/null 2>&1; then
  echo "  OK: $(playwright --version 2>/dev/null || echo 'installed')"
else
  echo "  WARN: 'npm install -g playwright' failed — browser commands will be unavailable"
  echo "        (try: sudo npm install -g playwright, or fix npm prefix)"
fi

echo
echo "[7/8] Installing Chromium for Playwright ..."
if npx playwright install chromium >/dev/null 2>&1; then
  echo "  OK"
else
  echo "  WARN: chromium install failed — 'playwright screenshot' will not work"
fi

echo
echo "[8/8] Verifying config files (already initialized in step [0/8]) ..."
[ -f .env ] && echo "  OK: .env present" || echo "  WARN: .env missing"
[ -f config/agents.json ] && echo "  OK: config/agents.json present" || echo "  WARN: config/agents.json missing"

echo
echo "============================================================"
echo " Installation complete."
echo
echo " Authentication:"
echo "   Claude is used via your installed Claude Code CLI subscription"
echo "   (no ANTHROPIC_API_KEY required). If you have not logged in yet,"
echo "   run:  claude login"
echo
echo " Next steps:"
echo "   1. Edit .env  — put ELEVENLABS_API_KEY (voice transcription)."
echo "   2. Edit config/agents.json — configure agents and put Telegram"
echo "      bot tokens in the files referenced by telegram_bot_token_file"
echo "      (recommended location: config/<agent>-bot-token)."
echo "   3. Run start.command (double-click in Finder)."
echo "============================================================"
pause
