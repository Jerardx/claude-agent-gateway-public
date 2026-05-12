@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title ClaudeAgent - stop

set LOCK=data\.gateway.lock

if not exist "%LOCK%" (
    echo No lock file at %LOCK% - bot is probably not running.
    echo If you still see a python.exe process, run:
    echo     tasklist ^| findstr python
    echo     taskkill /F /PID ^<pid^>
    pause
    exit /b 0
)

set /p PID=<"%LOCK%"
if "%PID%"=="" (
    echo Lock file is empty - cannot determine PID.
    del "%LOCK%" >nul 2>&1
    pause
    exit /b 1
)

echo Killing ClaudeAgent process tree (PID %PID%) ...
taskkill /F /T /PID %PID% 2>nul
if errorlevel 1 (
    echo   Process %PID% was not running. Cleaning stale lock.
) else (
    echo   OK - terminated.
)

if exist "%LOCK%" del "%LOCK%" >nul 2>&1
echo Done.
pause
