@echo off
setlocal
cd /d "%~dp0\..\..\..\.."
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG9-Run-RecoveryAcceptance.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo PG-9.3 recovery acceptance is not fully passed. Review PG9-Reports.
pause
exit /b %RC%
