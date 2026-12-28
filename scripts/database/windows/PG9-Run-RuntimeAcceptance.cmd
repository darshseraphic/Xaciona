@echo off
setlocal
cd /d "%~dp0\..\..\..\.."
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG9-Run-RuntimeAcceptance.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo PG-9.2 runtime acceptance failed. Review the PG9-Reports folder.
pause
exit /b %RC%
