@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title ClaudeAgent - restart

echo.
echo ============================================================
echo  ClaudeAgent restart
echo  - Waiting 4s so the current bot can flush its last reply...
echo ============================================================

:: Wait a few seconds so the running bot can finish its current turn
:: (otherwise we'd kill ourselves mid-response).
timeout /t 4 /nobreak >nul

set LOCK=data\.gateway.lock
if exist "%LOCK%" (
    set /p PID=<"%LOCK%"
    if defined PID (
        echo Killing PID !PID! ^(process tree^) ...
        taskkill /F /T /PID !PID! 2>nul
    )
    if exist "%LOCK%" del "%LOCK%" >nul 2>&1
) else (
    echo No lock file - assuming bot is already stopped.
)

:: Brief cleanup delay
timeout /t 2 /nobreak >nul

echo.
echo Starting new instance in a fresh console window...
start "ClaudeAgent" cmd /c start.bat

echo Done. This restart window will close in 3s.
timeout /t 3 /nobreak >nul
