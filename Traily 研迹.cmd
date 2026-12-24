@echo off
setlocal
title %~n0
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0tools\start-local-accounts.ps1" %*
if errorlevel 1 pause
endlocal
