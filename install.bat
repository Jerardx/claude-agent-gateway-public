@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo ============================================================
echo  ClaudeAgent - Windows installer
echo ============================================================
echo.

echo [0/8] Creating data directories and initializing config files ...
if not exist data\memory      mkdir data\memory
if not exist data\logs        mkdir data\logs
if not exist data\media       mkdir data\media
if not exist data\inbox       mkdir data\inbox
if not exist data\instagram   mkdir data\instagram
echo   OK: data/ structure ready
echo.
if not exist .env (
    if exist .env.example (
        copy .env.example .env >nul
        echo   Created .env from .env.example
    ) else (
        call :write_default_env
        echo   Created .env from built-in defaults ^(.env.example was missing^)
    )
) else (
    echo   .env already exists - leaving as-is
)
if not exist config\agents.json (
    if exist config\agents.json.example (
        copy config\agents.json.example config\agents.json >nul
        echo   Created config\agents.json from example
    ) else (
        echo   WARN: config\agents.json.example is missing - cannot create agents.json
    )
) else (
    echo   config\agents.json already exists - leaving as-is
)

echo.
echo [1/8] Checking Python 3.11+ ...
python --version 2>nul | findstr /R "3\.1[1-9]\." >nul
if errorlevel 1 (
    echo   FAIL: Python 3.11 or newer is required.
    echo   Download: https://www.python.org/downloads/
    pause & exit /b 1
)
for /f "tokens=*" %%i in ('python --version') do echo   OK: %%i

echo.
echo [2/8] Checking Node.js 18+ (required for Playwright MCP) ...
node --version 2>nul | findstr /R "v[2-9][0-9]\." >nul
if errorlevel 1 (
    echo   FAIL: Node.js 18 or newer is required.
    echo   Download: https://nodejs.org/
    pause & exit /b 1
)
for /f "tokens=*" %%i in ('node --version') do echo   OK: Node %%i

echo.
echo [3/8] Checking Claude Code CLI (REQUIRED) ...
where claude >nul 2>&1
if errorlevel 1 (
    echo   FAIL: 'claude' CLI is required and not found in PATH.
    echo.
    echo   ClaudeAgent uses your Claude Code CLI subscription auth — there is
    echo   no API key in .env. Install the CLI and log in:
    echo     npm install -g @anthropic-ai/claude-code
    echo     claude login
    pause & exit /b 1
)
for /f "tokens=*" %%i in ('claude --version') do echo   OK: %%i

echo.
echo [4/8] Creating Python virtualenv (.venv) ...
if not exist .venv (
    python -m venv .venv
    echo   Created .venv
) else (
    echo   .venv already exists
)
call .venv\Scripts\activate.bat

echo.
echo [5/8] Installing Python packages ...
python -m pip install --upgrade pip uv >nul
uv pip install -e .
if errorlevel 1 (
    echo   FAIL: pip install failed
    pause & exit /b 1
)
echo   OK

echo.
echo [6/8] Installing Playwright CLI (npm global) ...
call npm install -g playwright
if errorlevel 1 (
    echo   WARN: 'npm install -g playwright' failed - browser commands will be unavailable
) else (
    for /f "tokens=*" %%i in ('playwright --version 2^>nul') do echo   OK: %%i
)

echo.
echo [7/8] Installing Chromium for Playwright ...
call npx playwright install chromium
if errorlevel 1 (
    echo   WARN: chromium install failed - 'playwright screenshot' will not work
) else (
    echo   OK
)

echo.
echo [8/8] Verifying config files (already initialized in step [0/8]) ...
if exist .env (echo   OK: .env present) else (echo   WARN: .env missing)
if exist config\agents.json (echo   OK: config\agents.json present) else (echo   WARN: config\agents.json missing)

echo.
echo ============================================================
echo  Installation complete.
echo.
echo  Authentication:
echo    Claude is used via your installed Claude Code CLI subscription
echo    (no ANTHROPIC_API_KEY required). If you have not logged in yet,
echo    run:  claude login
echo.
echo  Next steps:
echo    1. Edit .env  - put ELEVENLABS_API_KEY (voice transcription).
echo    2. Edit config\agents.json - configure agents and put Telegram
echo       bot tokens in the files referenced by telegram_bot_token_file
echo       (recommended location: config\^<agent^>-bot-token).
echo    3. Run start.bat
echo ============================================================
pause
goto :eof

:write_default_env
> .env echo # ClaudeAgent .env (auto-generated fallback)
>> .env echo # Claude is invoked via the installed Claude Code CLI subscription —
>> .env echo # no ANTHROPIC_API_KEY needed here.
>> .env echo.
>> .env echo ELEVENLABS_API_KEY=
>> .env echo HIKERAPI_KEY=
>> .env echo LOG_LEVEL=INFO
goto :eof
