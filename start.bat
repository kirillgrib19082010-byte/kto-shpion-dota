@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Spy Dota 2 - local server

where py >nul 2>nul
if %errorlevel%==0 (
  py -3 server.py %*
) else (
  python server.py %*
)

echo.
echo Server stopped. Press any key to close this window...
pause >nul
