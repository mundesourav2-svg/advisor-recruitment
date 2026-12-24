@echo off
rem Double-click after START has worked once. Opens the settings, then checks the Hunar key and creates the agents.
rem It places no calls.
title Check Hunar key
cd /d "%~dp0"
set PYTHONUTF8=1

if not exist .env goto startfirst

set PY=python
python --version >nul 2>&1
if errorlevel 1 set PY=py

echo.
echo  The settings file is opening in Notepad. Fill in your key and phone number,
echo  press Ctrl+S to save, then close Notepad. The check starts after that.
echo.
start /wait notepad .env

echo  Checking the key and creating the voice agents. This can take a few minutes...
echo.
%PY% -m scripts.live_check --agents
echo.
echo  Done. Lines that say pass are good. If you see fail or an error, take a screenshot.
pause
exit /b

:startfirst
echo.
echo  Please double-click START first, then come back to this file.
pause
exit /b 1
