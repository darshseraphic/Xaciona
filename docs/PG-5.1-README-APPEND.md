## PG-5 — Messaging, groups and conversation migration

PG-5 begins with a read-only PG-5.1 inventory/preflight. From the repository root on Windows PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\scripts\database\windows\PG5-Run-MessagingMigration.ps1
```

The runner uses the protected CurrentUser DPAPI `xaciona_migrator` credential, validates recent passed PG-4 reports, inspects the source SQLite database read-only and inspects `xaciona_pg42_test` in a read-only PostgreSQL transaction. It writes sanitized reports under `%LOCALAPPDATA%\XACIONA\PG5-Reports\`.

PG-5.1 does not import data, grant permissions or authorize production cutover. PG-5.2–PG-5.6 implementation follows after review of the real-host inventory.
