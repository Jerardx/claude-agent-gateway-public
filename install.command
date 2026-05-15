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

# ── Helpers for Python/Homebrew auto-install ──────────────────────────────
# These exist so a non-technical user double-clicking install.command on a
# fresh macOS doesn't hit a dead-end "Python 3.11+ required" message: the
# script will offer to install Homebrew + Python automatically, or print
# clean copy-pasteable commands if the user declines.

ask_yes() {
  # Y/N prompt, default Y. Returns 0 on yes (incl. just-Enter), 1 on no.
  local prompt="$1"
  local reply=""
  read -r -p "$prompt [Y/n] " reply || true
  case "${reply:-Y}" in
    [Nn]*) return 1 ;;
    *)     return 0 ;;
  esac
}

have_brew() { command -v brew >/dev/null 2>&1; }

brew_shellenv_eval() {
  # After a fresh Homebrew install, `brew` isn't yet in the current shell's
  # PATH. Source `brew shellenv` from the standard install paths so the
  # rest of this script can call `brew ...` and find brew-linked binaries.
  if [ -x /opt/homebrew/bin/brew ]; then
    eval "$(/opt/homebrew/bin/brew shellenv)"
  elif [ -x /usr/local/bin/brew ]; then
    eval "$(/usr/local/bin/brew shellenv)"
  fi
}

resolve_python() {
  # Set PYTHON_BIN to the first usable Python 3.11+. Returns 0 on success.
  PYTHON_BIN=""
  local cand ver
  for cand in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      ver=$("$cand" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)
      case "$ver" in
        3.11|3.12|3.13|3.14|3.15)
          PYTHON_BIN="$cand"
          return 0
          ;;
      esac
    fi
  done
  return 1
}

install_homebrew() {
  echo
  echo "  Installing Homebrew via the official installer."
  echo "  → macOS will ask for your login password — this is required so"
  echo "    Homebrew can write to /opt/homebrew (or /usr/local on Intel)."
  echo "    The installer prints a lot of output; that is normal."
  echo
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || return 1
  brew_shellenv_eval
}

install_python_via_brew() {
  echo
  echo "  Running: brew install python@3.12"
  brew install python@3.12 || return 1
  brew_shellenv_eval
}

print_python_help_brew_present() {
  echo
  echo "  Manual install (run in Terminal):"
  echo "    1. brew install python@3.12"
  echo "    2. Double-click install.command again."
}

print_python_help_no_brew() {
  echo
  echo "  Manual install (run in Terminal):"
  echo "    1. Install Homebrew:"
  echo '       /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  echo "    2. brew install python@3.12"
  echo "    3. Double-click install.command again."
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
if ! resolve_python; then
  echo "  Python 3.11+ not found on this system."
  echo
  if have_brew; then
    echo "  Homebrew is installed — fixing this is one command:"
    echo "    brew install python@3.12"
    echo
    if ask_yes "  Run it now?"; then
      install_python_via_brew || {
        echo "  FAIL: 'brew install python@3.12' did not finish cleanly." >&2
        print_python_help_brew_present
        pause
        exit 1
      }
      resolve_python || {
        echo "  FAIL: Python still not detected after brew install." >&2
        print_python_help_brew_present
        pause
        exit 1
      }
    else
      print_python_help_brew_present
      pause
      exit 1
    fi
  else
    echo "  Homebrew is also missing. Homebrew is the standard macOS"
    echo "  package manager — installing it once unlocks easy installs"
    echo "  of Python, Node, and everything else this project needs."
    echo
    echo "  This installer can do both steps for you:"
    echo "    1. Install Homebrew (asks for your macOS password)"
    echo "    2. Run 'brew install python@3.12'"
    echo
    if ask_yes "  Do both now?"; then
      install_homebrew || {
        echo "  FAIL: Homebrew install did not finish." >&2
        print_python_help_no_brew
        pause
        exit 1
      }
      install_python_via_brew || {
        echo "  FAIL: 'brew install python@3.12' did not finish cleanly." >&2
        print_python_help_brew_present
        pause
        exit 1
      }
      resolve_python || {
        echo "  FAIL: Python still not detected after install." >&2
        print_python_help_brew_present
        pause
        exit 1
      }
    else
      print_python_help_no_brew
      pause
      exit 1
    fi
  fi
fi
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
