#!/bin/bash
# ClaudeAgent — macOS stopper. Counterpart to stop.bat.
# Reads PID from data/.gateway.lock, sends SIGTERM, escalates to SIGKILL
# if the process is still alive after a short grace window.

set -u
cd "$(dirname "$0")"

LOCK="data/.gateway.lock"

pause() {
  echo
  read -n 1 -s -r -p "Press any key to close..."
  echo
}

if [ ! -f "$LOCK" ]; then
  echo "No lock file at $LOCK — bot is probably not running."
  echo "If you still see a python process, run:"
  echo "    ps aux | grep claude_agent"
  echo "    kill -9 <pid>"
  pause
  exit 0
fi

PID=$(cat "$LOCK" 2>/dev/null | tr -d '[:space:]')
if [ -z "$PID" ]; then
  echo "Lock file is empty — cannot determine PID."
  rm -f "$LOCK"
  pause
  exit 1
fi

if ! ps -p "$PID" >/dev/null 2>&1; then
  echo "Process $PID is not alive. Cleaning stale lock."
  rm -f "$LOCK"
  pause
  exit 0
fi

echo "Stopping ClaudeAgent (PID $PID) ..."
# Try graceful first — Python's signal handler flushes logs and releases the lock.
kill -TERM "$PID" 2>/dev/null || true

# Wait up to 5s for it to exit on its own.
for _ in 1 2 3 4 5; do
  sleep 1
  if ! ps -p "$PID" >/dev/null 2>&1; then
    echo "  OK — terminated."
    rm -f "$LOCK"
    pause
    exit 0
  fi
done

echo "  Did not exit after SIGTERM — sending SIGKILL ..."
kill -KILL "$PID" 2>/dev/null || true
sleep 1
if ps -p "$PID" >/dev/null 2>&1; then
  echo "  WARN: process $PID is still alive — manual kill -9 may be needed"
else
  echo "  OK — killed."
fi

rm -f "$LOCK"
echo "Done."
pause
