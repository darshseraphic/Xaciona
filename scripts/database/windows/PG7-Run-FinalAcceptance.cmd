@echo off
setlocal
set "SCRIPT=%~dp0PG7-Run-FinalAcceptance.ps1"
if not exist "%SCRIPT%" (
  echo PG7-Run-FinalAcceptance.ps1 was not found.
  exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" -PostgreSQLDatabase "xaciona_pg42_test" -Execute
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" (
  echo PG-7 final acceptance stopped. Review the latest PG7-final-acceptance report.
) else (
  echo PG-7.5 through PG-7.8 acceptance completed successfully.
)
pause
exit /b %RESULT%
