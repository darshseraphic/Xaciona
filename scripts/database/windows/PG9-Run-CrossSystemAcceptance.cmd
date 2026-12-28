@echo off
setlocal
set "SCRIPT=%~dp0PG9-Run-CrossSystemAcceptance.ps1"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
set "EXITCODE=%ERRORLEVEL%"
echo.
if not "%EXITCODE%"=="0" (
  echo PG-9.1 needs review or was blocked. Review the report above.
) else (
  echo PG-9.1 cross-system acceptance passed.
)
pause
exit /b %EXITCODE%
