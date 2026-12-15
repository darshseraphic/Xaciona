# XACIONA PG-5.1 — Read-only Messaging/Groups Preflight

**Status:** Implemented; Windows-host acceptance pending.  
**Target:** `xaciona_pg42_test` (or another explicitly selected `xaciona_pg42_*` staging database).  
**Source:** Existing SQLite `officechat.db`.  
**Writes:** None.  
**Production cutover:** Not authorized.

## Scope delivered

This patch implements the first PG-5 gate: a read-only inventory and preflight for the source data and the isolated PostgreSQL target. It does not yet implement PG-5.2–PG-5.6 data import or runtime acceptance. The next implementation increment will extend this same package/orchestrator after the real source inventory has been reviewed.

The source inventory covers the 11 PG-5-owned tables:

- `groups`
- `members`
- `conversation_user_state`
- `group_member_events`
- `blocked_users`
- `messages`
- `message_reactions`
- `message_stars`
- `message_reports`
- `message_user_deletions`
- `message_user_hidden`

It also inventories the referenced `files` metadata subset required to satisfy `messages.file_id` during PG-5. It does not copy file metadata or physical blobs.

## Preflight validations

The preflight checks:

1. SQLite source is a regular file, not a symlink/reparse point, and opens in URI read-only mode with `PRAGMA query_only=ON` and one read transaction.
2. Required tables and columns exist, including message columns introduced by the SQLite additive migrations and the historical `deleted_for_everyone` field required by the target contract.
3. `PRAGMA integrity_check` and `PRAGMA foreign_key_check` pass.
4. Group kinds and member roles are valid.
5. DM names follow `dm:<lower-user-id>:<higher-user-id>` and each DM has exactly that two-member pair.
6. Reply references and message file references resolve. A missing file-metadata dependency blocks readiness.
7. Unresolved forward references and conversation read cursors are reported as warnings and are not rewritten.
8. Expired messages remain in the source inventory; expiry does not exclude rows.
9. Per-table row counts and deterministic SHA-256 digests are generated without reporting message content or binary values.
10. PG-4 acceptance reports are checked for phase, success, source/target identity, mode and no-cutover invariants.
11. PostgreSQL is inspected through `xaciona_migrator` with transaction-local `SET ROLE xaciona_owner` in a read-only transaction.
12. The full PG-3 application schema is validated, PG-5-owned target tables plus the `files` dependency table must be empty, and target users must reconcile exactly with SQLite.
13. Runtime grants required by PG-5 routes are inventoried. Missing grants are reported as an apply-time requirement; PG-5.1 does not grant permissions.

## Operator command

Run from the XACIONA repository root in Windows PowerShell 5.1:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

.\scripts\database\windows\PG5-Run-MessagingMigration.ps1
```

The wrapper discovers the latest recent accepted reports by phase. To specify reports manually:

```powershell
.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG41Report '<full path to passed PG-4.1 report>' `
    -PG42Report '<full path to PG-4.2 verify-only report>' `
    -PG43Report '<full path to PG-4.3–PG-4.6 verify-only report>' `
    -PG46RuntimeReport '<full path to PG-4.6 runtime report>'
```

The wrapper uses the existing CurrentUser DPAPI-protected `xaciona_migrator` credential. It restores the original process environment and clears in-memory credential references in `finally`.

Reports are written under:

```text
%LOCALAPPDATA%\XACIONA\PG5-Reports\
```

## Expected statuses

- `ready_for_apply` — no source blockers, PG-4 prerequisites are accepted, PG-4 users match, and target PG-5 tables are empty.
- `ready_for_apply_with_warnings` — ready to proceed, but historical forwarding/read-cursor anomalies or expected runtime grants require review.
- `blocked` — source integrity/schema/reference issues, mismatched PG-4 users, non-empty target data, wrong DB identity, or incomplete schema.

The report always sets:

```json
{
  "mode": "dry_run",
  "writes_performed": false,
  "sqlite_source_modified": false,
  "cutover_authorized": false
}
```

Do not execute PG-5 apply based only on a `ready_for_apply_with_warnings` status. Review each warning first. PG-5.2–PG-5.6 apply support will be delivered in the next implementation increment.

## Files added

- `tools/database_migration/pg5_preflight.py`
- `scripts/database/pg5_migrate_messaging.py`
- `scripts/database/windows/PG5-Run-MessagingMigration.ps1`
- `tests/database_migration/test_pg5_preflight.py`
- `docs/PG-5.1-PREFLIGHT-IMPLEMENTATION.md`
- `docs/PG-5-HANDOFF-UPDATE.md`

No existing application routes, database schema, frontend assets, credentials, or production configuration are modified by this patch.

## Validation performed in the patch workspace

- Python compilation: passed.
- PG-5.1 synthetic SQLite preflight tests: 11 passed.
- Existing PostgreSQL schema tests: passed.
- Existing PostgreSQL backend tests: passed.
- Combined targeted test run: 65 passed.

This is offline validation of the patch workspace. It is not a live Windows/DPAPI/PostgreSQL host acceptance result.
