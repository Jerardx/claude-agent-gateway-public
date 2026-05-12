@echo off
setlocal
cd /d "%~dp0"

echo.
echo Re-creating .env and config\agents.json from examples
echo (existing files are NOT overwritten)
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
echo Done. To force re-create, delete the file first and run this script again.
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
