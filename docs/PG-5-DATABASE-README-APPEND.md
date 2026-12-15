
## PG-5: combined messaging, groups and conversation migration

PG-5.1 performs the read-only inventory. PG-5.2–PG-5.5 are performed by one
atomic importer, and PG-5.6 runs the real FastAPI HTTP/WebSocket acceptance
probe after Apply or VerifyOnly. The importer preserves all 11 PG-5-owned
tables and only the file-metadata subset referenced by `messages.file_id`.
Physical blobs, full file inventory, uploads/approvals and polls remain PG-6.

Run from the project root under the Windows account that owns the CurrentUser
DPAPI PostgreSQL credentials:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

$PG51 = "$env:LOCALAPPDATA\XACIONA\PG5-Reports\PG51-preflight-<run-id>.json"

# Default mode is dry-run; no imported rows are written.
.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 -PG51Report $PG51

# Only after reviewing a ready_for_apply dry-run report:
.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 -PG51Report $PG51 -Apply

# Independent verification with the original successful apply report:
$ApplyReport = "<full path from the Apply output>"
.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG51Report $PG51 -StateMigrationReport $ApplyReport -VerifyOnly
```

Use actual report paths; do not type placeholders containing angle brackets.
The PG-5.1 warning `runtime_permissions_require_pg5_apply` is expected on a
fresh PG-5 target: Apply grants only the enumerated table/sequence permissions
inside the atomic transaction and verifies the runtime role remains restricted.
Do not issue manual blanket grants. Never rerun Apply after a committed PG-5
transaction; if runtime acceptance fails after Apply, fix it and run VerifyOnly
with the original Apply report. SQLite remains the production source until
PG-10 cutover is explicitly accepted. Keep all per-run JSON reports local and
out of Git.

See `docs/PG-5.2-5.6-COMBINED-IMPLEMENTATION.md` for table ownership, security,
report details and host-acceptance limitations.
