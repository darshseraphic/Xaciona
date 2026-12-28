@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG9-Apply-AdministratorOperations.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo PG-9.1 administrator operations migration did not complete. Review the report above.
)
pause
exit /b %RC%
