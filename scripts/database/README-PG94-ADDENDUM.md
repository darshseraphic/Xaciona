## PG-9.4.1 — read-only operational inventory

From the XACIONA root on Windows, with `.venv` installed and the accepted PG-9.3 recovery report present:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$env:PYTHONPATH = "$PWD;$PWD\src"
& ".\scripts\database\windows\PG94-Run-OperationalReadiness.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" `
    -ApplicationProcesses 1
```

Pass the actual web/application worker process count. The runner requires the local PostgreSQL 18 service to already be running; it does not start or restart it. It uses CurrentUser DPAPI credentials and writes a sanitized report to `%LOCALAPPDATA%\XACIONA\PG9-Reports`. `inventory_complete` is PG-9.4.1 collection status, not overall PG-9.4 acceptance.
