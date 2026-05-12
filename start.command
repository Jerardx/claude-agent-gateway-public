#!/bin/bash
# ClaudeAgent — macOS launcher. Counterpart to start.bat.
# Double-click in Finder to start the bot.

set -u
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo ".venv not found or python missing. Run install.command first."
  read -n 1 -s -r -p "Press any key to close..."
  exit 1
fi

echo
echo "============================================================"
echo " ClaudeAgent is running."
echo " - Press Ctrl+C to stop the bot."
echo " - You can close this Terminal window only AFTER the bot"
echo "   has actually exited (no more 'agent X started' lines)."
echo "   If unsure, run stop.command from Finder."
echo "============================================================"
echo

# `exec` so signals (Ctrl+C / SIGTERM) reach the python process directly,
# instead of bouncing through this shell.
exec .venv/bin/python -m claude_agent
