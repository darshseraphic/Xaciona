@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG8-Run-FinalAcceptance.ps1"
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
  echo PG-8 FINAL ACCEPTANCE DID NOT PASS. Review the console and report.
) else (
  echo PG-8 FINAL ACCEPTANCE PASSED.
)
pause
exit /b %EXIT_CODE%
