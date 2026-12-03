@echo off
cd /d "%~dp0"
title Xaciona

if exist ".venv\Scripts\python.exe" goto run

set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul && set "PY=py -3"
if defined PY goto make
python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul && set "PY=python"
if defined PY goto make
echo.
echo Python 3.10 or newer was not found on this computer.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH", then run this again.
pause
exit /b 1

:make
echo Setting up Xaciona for the first time.
echo This downloads about 30 MB, needs internet this one time only, and can take a few minutes.
echo.
%PY% -m venv .venv
if errorlevel 1 goto fail
echo Installing components...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fail

:run
echo.
echo Starting Xaciona...
".venv\Scripts\python.exe" run.py --https %*
echo.
echo Xaciona has stopped.
pause
exit /b 0

:fail
echo.
echo Setup failed. Scroll up to see why. If it mentions pypi.org or a connection error,
echo this computer needs internet for the first setup (afterwards it works offline).
rmdir /s /q .venv 2>nul
pause
exit /b 1
