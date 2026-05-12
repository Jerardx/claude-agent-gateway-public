#!/bin/bash
# ClaudeAgent — macOS restarter. Counterpart to restart.bat.
# 1. Wait a few seconds so the bot can flush its current reply.
# 2. Kill the existing process (SIGTERM, then SIGKILL fallback).
# 3. Open a new Terminal window running start.command.

set -u
cd "$(dirname "$0")"

LOCK="data/.gateway.lock"

echo
echo "============================================================"
echo " ClaudeAgent restart"
echo " - Waiting 4s so the current bot can flush its last reply..."
echo "============================================================"
sleep 4

if [ -f "$LOCK" ]; then
  PID=$(cat "$LOCK" 2>/dev/null | tr -d '[:space:]')
  if [ -n "$PID" ] && ps -p "$PID" >/dev/null 2>&1; then
    echo "Killing PID $PID ..."
    kill -TERM "$PID" 2>/dev/null || true
    # graceful window
    for _ in 1 2 3 4 5; do
      sleep 1
      ps -p "$PID" >/dev/null 2>&1 || break
    done
    if ps -p "$PID" >/dev/null 2>&1; then
      kill -KILL "$PID" 2>/dev/null || true
    fi
  fi
  rm -f "$LOCK"
else
  echo "No lock file — assuming bot is already stopped."
fi

# Brief cleanup delay
sleep 2

echo
echo "Starting new instance in a fresh Terminal window..."
# `open -a Terminal` opens the script in a NEW Terminal window so this one
# can close cleanly. Without it, exec'ing start.command here would chain
# into the running script and you'd lose the restart console.
open -a Terminal "$(pwd)/start.command"

echo "Done. This restart window will close in 3s."
sleep 3
