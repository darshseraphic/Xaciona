@echo off
setlocal
set "SCRIPT=%~dp0PG8-Run-PerformanceBaseline.ps1"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo PG-8.1 baseline failed. Review the PG8 report directory.
)
pause
exit /b %RESULT%
