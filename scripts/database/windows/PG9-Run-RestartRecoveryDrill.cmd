@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG9-Run-RestartRecoveryDrill.ps1" %*
set "EXITCODE=%ERRORLEVEL%"
echo.
if not "%EXITCODE%"=="0" echo PG-9.3 restart recovery drill did not pass. Review the PG9-Reports evidence.
pause
exit /b %EXITCODE%
