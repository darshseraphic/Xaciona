@echo off
cd /d "%~dp0"
title XACIONA

if exist ".venv\Scripts\python.exe" goto install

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
echo Setting up XACIONA for the first time.
echo This downloads about 30 MB, needs internet this one time only, and can take a few minutes.
echo.
%PY% -m venv .venv
if errorlevel 1 goto fail
:install
echo Checking and installing required components...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto install_fail

:run
echo.
echo Starting XACIONA...
".venv\Scripts\python.exe" run.py --https %*
echo.
echo XACIONA has stopped.
pause
exit /b 0

:fail
echo.
echo Python environment setup failed. Scroll up to see why.
pause
exit /b 1

:install_fail
echo.
echo Dependency installation failed. Scroll up to see why.
echo Check the internet connection, then run start.bat again.
pause
exit /b 1
