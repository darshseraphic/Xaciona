# XACIONA PG-5.6 Audit Isolation and Diagnostic Hotfix

## Purpose

This hotfix addresses the remaining PG-5.6 runtime acceptance ambiguity without changing production application routes, PostgreSQL grants, or migrated data.

The PG-5 runtime harness previously intercepted `app.request_security.record_standalone_event`, which covers the outer `AllowedHostMiddleware` callback. XACIONA's HTTP security middleware (`app.middleware.security`) has a second audit path and calls `core._audit_security_event` directly for rejected origin, CSRF, and administrator requests. That separate callback could still touch PG-7 audit tables while PG-7 has not yet migrated/authorized those tables.

The patched PG-5.6 child-process harness now captures both audit callback paths in memory. Host/origin/CSRF and application authorization checks remain active. Only durable audit persistence is isolated for this PG-5 test process; PG-7 remains responsible for audit persistence, chain integrity, keys, and privileges.

The hotfix also enriches generic runtime failures with safe PostgreSQL diagnostics: stage, exception type, SQLSTATE, server severity, and sanitized schema/table/column/constraint identifiers. It does not record SQL statements, bind values, passwords, token values, message bodies, request bodies, or arbitrary server messages.

## Files replaced

1. `tools/database_migration/pg5_runtime_acceptance.py`
   - Captures the application's `core._audit_security_event` callback in memory during PG-5.6.
   - Retains the existing in-memory host rejection callback.
   - Adds stage markers around major runtime steps.
   - Adds safe PostgreSQL diagnostic fields when runtime acceptance fails.
   - Reports the count of PG-7 audit events captured in memory.

2. `tests/database_migration/test_pg5_runtime_acceptance.py`
   - Adds tests ensuring the audit capture contains only event type/result.
   - Adds tests ensuring diagnostic reporting exposes only safe PostgreSQL metadata.

## Security boundaries

- No new PostgreSQL grants are made.
- Do not grant `xaciona_app` access to `security_audit_events`, `security_audit_chain_state`, `security_audit_checkpoints`, `security_audit_alerts`, or `security_events` as a PG-5 workaround.
- No application middleware or route source is changed.
- No SQLite or PostgreSQL application data is changed by installing the patch.
- Runtime acceptance still uses disposable fixtures and must report successful cleanup.
- This does not validate PG-7 audit persistence; it explicitly defers that work to PG-7.

## Installation

Extract the patch into the XACIONA repository root and allow the two listed files to be replaced. Back up or commit the current working tree first.

Compile:

```powershell
.\.venv\Scripts\python.exe -m py_compile `
    .\tools\database_migration\pg5_runtime_acceptance.py `
    .\tests\database_migration\test_pg5_runtime_acceptance.py
```

## Acceptance rerun

Use the original committed PG-5 Apply report. Do not repeat `-Apply`.

```powershell
$PG51 = Join-Path `
    "$env:LOCALAPPDATA\XACIONA\PG5-Reports" `
    "PG51-preflight-20261215-191848-643-06fdb3e0.json"

$ApplyReport = Join-Path `
    "$env:LOCALAPPDATA\XACIONA\PG5-Reports" `
    "PG5-messaging-apply-20261215-195812-858-fae10c6e.json"

.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG51Report $PG51 `
    -StateMigrationReport $ApplyReport `
    -VerifyOnly
```

If this still fails with SQLSTATE `42501`, inspect the `diagnostics.stage`, `diagnostics.schema`, and `diagnostics.table` fields in the newest `PG5-runtime-*.json`. Those identify the precise missing object privilege without exposing data.

## Offline tests performed

- `tests/database_migration/test_pg5_messaging.py`
- `tests/database_migration/test_pg5_runtime_acceptance.py`
- Python compilation of the patched runtime module

Result in the isolated implementation workspace: 23 tests passed.

Live Windows/DPAPI/PostgreSQL acceptance remains pending.
