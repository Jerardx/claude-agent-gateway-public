@echo off
cd /d "%~dp0"
title ClaudeAgent
if not exist .venv\Scripts\python.exe (
    echo .venv not found. Run install.bat first.
    pause & exit /b 1
)

echo.
echo ============================================================
echo  ClaudeAgent is running.
echo  - Press Ctrl+C to stop the bot.
echo  - DO NOT close this window with the [X] button - the Python
echo    process may keep running in the background. Use Ctrl+C,
echo    or run stop.bat to terminate a stuck instance.
echo ============================================================
echo.

".venv\Scripts\python.exe" -m claude_agent

echo.
echo ============================================================
echo  Bot has exited. Press any key to close this window.
echo ============================================================
pause >nul
