@echo off
setlocal
set "SCRIPT=%~dp0PG8-Run-HealthObservabilityAcceptance.ps1"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo PG-8.4/8.5 health and observability acceptance failed. Review the PG8 report directory.
)
pause
exit /b %RESULT%
