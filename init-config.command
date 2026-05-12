#!/bin/bash
# ClaudeAgent — macOS config initializer. Counterpart to init-config.bat.
# Re-creates .env and config/agents.json from their *.example templates.
# Existing files are NEVER overwritten.

set -u
cd "$(dirname "$0")"

pause() {
  echo
  read -n 1 -s -r -p "Press any key to close..."
  echo
}

echo
echo "Re-creating .env and config/agents.json from examples"
echo "(existing files are NOT overwritten)"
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
echo "Done. To force re-create, delete the file first and run this script again."
pause
