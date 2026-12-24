@echo off
setlocal
set "SCRIPT=%~dp0PG7-Run-HostChecks.ps1"
if not exist "%SCRIPT%" (
  echo PG7-Run-HostChecks.ps1 was not found.
  pause
  exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
