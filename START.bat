@echo off
rem Double-click to run the app on Windows. Keep the window open while using it.
title Advisor recruitment - keep this window open
cd /d "%~dp0"
set PYTHONUTF8=1

if not exist requirements.txt goto notextracted

set PY=python
python --version >nul 2>&1
if errorlevel 1 set PY=py
%PY% --version >nul 2>&1
if errorlevel 1 goto nopython

if not exist .env copy .env.example .env >nul

echo.
echo  Getting ready. The first time takes a few minutes. Please wait...
echo.
%PY% -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto noinstall

echo  Ready. Your browser will open by itself.
echo  KEEP THIS WINDOW OPEN. Closing it stops the app.
echo.
start "" /min cmd /c "timeout /t 5 /nobreak >nul & start http://localhost:8000"
%PY% -m uvicorn app.main:create_app --factory --port 8000
echo.
echo  The app has stopped. If you did not stop it, take a screenshot of this window.
pause
exit /b

:notextracted
echo.
echo  The other files are missing. Right-click the zip, choose Extract All,
echo  then open START from inside the extracted folder.
pause
exit /b 1

:nopython
echo.
echo  Python was not found. Install Python 3.13 from the Microsoft Store, then try again.
pause
exit /b 1

:noinstall
echo.
echo  Setup did not finish. Check your internet connection and try again.
echo  If it happens twice, take a screenshot of this window.
pause
exit /b 1
