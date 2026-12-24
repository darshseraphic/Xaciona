@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG8-Run-QueryIndexLoadAcceptance.ps1" %*
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" (
  echo PG-8.6 / PG-8.7 acceptance FAILED. Review the console and report.
) else (
  echo PG-8.6 / PG-8.7 acceptance PASSED.
)
pause
exit /b %RESULT%
