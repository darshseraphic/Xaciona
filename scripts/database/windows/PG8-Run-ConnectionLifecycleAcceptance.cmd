@echo off
setlocal
set "SCRIPT=%~dp0PG8-Run-ConnectionLifecycleAcceptance.ps1"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo PG-8.3 connection lifecycle acceptance failed. Review the PG8 report directory.
)
pause
exit /b %RESULT%
