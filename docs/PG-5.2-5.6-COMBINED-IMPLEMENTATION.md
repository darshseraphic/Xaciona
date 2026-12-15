# XACIONA PG-5.2–PG-5.6 Combined Messaging Migration Implementation

**Priority:** Critical  
**Target:** `xaciona_pg42_test` (or another explicitly selected `xaciona_pg42_*` staging database)  
**Source:** SQLite `officechat.db`, opened read-only  
**Status:** Implementation and offline tests completed; Windows/DPAPI/live PostgreSQL host acceptance pending  
**Production cutover:** Not authorized

## 1. Scope

This implementation completes the PG-5.2 through PG-5.6 tooling in one coordinated workflow. It does not modify application routes, frontend assets, or the PG-3 schema baseline.

The importer handles the 11 PG-5-owned tables:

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

It also imports only the seven-column metadata subset for `files` records referenced by `messages.file_id`: `id`, `group_id`, `uploader_id`, `name`, `size`, `mime`, `created_at`. It does not migrate physical file bytes, uploads, approvals, polls, options or votes; those remain PG-6.

The existing XACIONA model is retained: rows in `groups` represent regular chats, announcement groups and direct messages. No separate conversations table is created.

## 2. Implementation files

### New files

| File | Responsibility |
|---|---|
| `tools/database_migration/pg5_messaging.py` | PG-5.2–PG-5.5 dry-run, transactional import, digests, sequence handling and verify-only |
| `tools/database_migration/pg5_runtime_acceptance.py` | PG-5.6 real FastAPI HTTP/WebSocket acceptance with disposable fixtures |
| `scripts/database/pg5_migrate_messaging.py` | Migration CLI |
| `scripts/database/pg5_runtime_acceptance.py` | Runtime acceptance CLI |
| `tests/database_migration/test_pg5_messaging.py` | Import ordering, batching, digest, reply and sequence tests |
| `tests/database_migration/test_pg5_runtime_acceptance.py` | Runtime helper, credential-hash and report-safety tests |
| `docs/PG-5.2-5.6-COMBINED-IMPLEMENTATION.md` | This implementation record |
| `docs/PG-5-CODEX-HANDOFF-APPEND.md` | Append-only handoff update for `codex.md` |
| `docs/PG-5-DATABASE-README-APPEND.md` | Append-only operator runbook addition |

### Existing file replaced

` scripts/database/windows/PG5-Run-MessagingMigration.ps1 ` replaces the PG-5.1 inventory-only wrapper with the unified dry-run/apply/verify-only orchestrator. The existing `tools/database_migration/pg5_preflight.py` from PG-5.1 is reused and is not replaced by this patch.

No other application or schema file is intended to change. If the live source reveals a genuine schema defect, add a new PG-3.4 versioned migration; never edit the applied PG-3.3 baseline in place.

## 3. Subphase implementation

| Subphase | Implementation |
|---|---|
| PG-5.2 | Imports groups, DMs, memberships, conversation-user state, membership events and directional block relationships. |
| PG-5.3 | Imports messages and referenced file metadata; preserves explicit IDs; inserts message rows with `reply_to_id` temporarily NULL and restores replies after all IDs exist; preserves `forwarded_from_id` verbatim. |
| PG-5.4 | Imports reactions, stars, reports, per-user deletion records and per-user hidden records as separate tables. |
| PG-5.5 | Performs deterministic per-table digest reconciliation, relationship checks, explicit identity sequence restart, and least-privilege application grants before committing. |
| PG-5.6 | Exercises the real FastAPI application, app DB adapter, HTTP routes and WebSocket path using disposable users' sessions, DM/block/message probes and deterministic fixture cleanup. |

## 4. Data safety and atomicity

- SQLite is opened read-only, `query_only` is enabled, and the importer uses a consistent read transaction.
- The current source digests must still match the accepted PG-5.1 report before apply.
- Only an isolated `xaciona_pg42_*` database is accepted.
- The migrator connects as `xaciona_migrator` and assumes `xaciona_owner` only inside the migration transaction.
- Every PG-5 table and the `files` table must be empty before a fresh apply. The importer does not upsert, merge or overwrite target rows.
- Every PG-5 row, referenced file-metadata row, permission grant and identity sequence restart is part of one PostgreSQL transaction. Any import/reconciliation failure rolls back that transaction.
- `groups`, `messages` and `group_member_events` identity sequences are restarted transactionally above their imported maximum IDs.
- A committed apply must not be repeated. Use `-VerifyOnly` with the original successful apply report.
- If the runtime probe fails after the data transaction committed, fix the runtime issue and run `-VerifyOnly`; never rerun `-Apply`.
- Message bodies, file bytes, credentials, token hashes and raw session tokens are never written to migration reports.
- PostgreSQL remains authoritative for durable messaging state; Redis is not used by this import.
- SQLite remains the production source until PG-10 explicitly authorizes cutover.

## 5. Runtime acceptance

The PG-5.6 runtime harness uses the actual XACIONA FastAPI application against PostgreSQL as `xaciona_app`; synthetic session and cleanup operations use `xaciona_migrator`/`xaciona_owner`. It checks:

- application DB role identity and access to PG-5 messaging tables;
- message/file-reference and reply-reference integrity, canonical DM identity, and distinct per-user hidden/deletion relations;
- application policy contracts for chat posting, `readonly`, group administration and DM management;
- group listing/member access and manager-only member-event route access;
- starred-message route;
- DM create/reuse and blocked-DM rejection;
- non-member private-history denial;
- WebSocket ping/pong and sender/recipient message delivery;
- history ordering and pagination;
- cleanup of synthetic sessions, messages, blocks, DMs and temporary conversation-state changes.

The runtime report is accepted only when every reported check is true, all temporary sessions/messages/blocks/conversation-state probes are removed or restored, no raw tokens or message bodies are reported, and cutover remains unauthorized. It requires the actual staging data to contain an eligible chat with a group manager, a non-manager member, and a third eligible non-member account. If no safe fixture exists, the probe blocks rather than modifying real memberships to manufacture one.

## 6. Windows operator workflow

Run commands from the XACIONA repository root under the Windows account that owns the existing CurrentUser DPAPI credentials. The runner uses `.venv\Scripts\python.exe` and the protected PostgreSQL role credentials. It restores process environment variables and clears in-memory credential references on exit.

### Dry-run (default; no imported-row writes)

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

$PG51 = "$env:LOCALAPPDATA\XACIONA\PG5-Reports\PG51-preflight-<your-run-id>.json"

.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG51Report $PG51
```

Use the actual PG-5.1 report filename. The current source/target and prerequisite report identities are revalidated; the accepted PG-5.1 warning `runtime_permissions_require_pg5_apply` is allowed because the enumerated runtime grants are applied transactionally during PG-5 Apply.

Expected dry-run result: `mode=dry_run`, `status=ready_for_apply`, `writes_performed=false`.

### Apply (only after reviewing dry-run report)

```powershell
.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG51Report $PG51 `
    -Apply
```

The wrapper executes the single atomic data import, then starts PG-5.6 HTTP/WebSocket runtime acceptance. It prints the data-apply and runtime report paths. Save the data-apply report path for independent verification.

Expected data result: `mode=apply`, `status=passed`, `writes_performed=true`, `sqlite_source_modified=false`, `cutover_authorized=false`.

### Independent VerifyOnly

```powershell
$ApplyReport = "<full path printed by the successful PG-5 Apply>"

.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG51Report $PG51 `
    -StateMigrationReport $ApplyReport `
    -VerifyOnly
```

Do not type the placeholder literally. Replace it with the actual full JSON report path. VerifyOnly checks the source still matches the original apply snapshot, the target digests and sequences match, and then reruns runtime acceptance.

## 7. Reports

Reports are written locally under `%LOCALAPPDATA%\XACIONA\PG5-Reports`:

- `PG5-messaging-dry-run-<run-id>.json`
- `PG5-messaging-apply-<run-id>.json`
- `PG5-messaging-verify-<run-id>.json`
- `PG5-runtime-<run-id>.json`
- `PG5-ACCEPTANCE-<run-id>.md`

Keep the reports local; do not commit reports from real user data. Reports contain counts, digests, checks and sanitized status only.

## 8. Offline validation performed in implementation workspace

- `python -m compileall -q` across PG-5 migration modules and CLIs: passed.
- Both PG-5 CLI `--help` commands: passed.
- `python -m pytest tests/database tests/database_migration tests/test_postgresql_schema.py -q`: **204 passed**.
- Full project `python -m pytest -q`: timed out in this implementation environment after reaching approximately 61%; no full-suite pass is claimed.

This environment did not have Windows PowerShell, Windows DPAPI credentials, Psycopg or a live PostgreSQL service. Therefore, the Windows runner, real target import and live HTTP/WebSocket acceptance have not been executed here. Those remain host-acceptance gates.

## 9. Current milestone state

PG-5.1 was executed on the user's Windows host and returned `ready_for_apply_with_warnings`. Its source integrity, SQLite foreign keys, PostgreSQL schema, DM identities, message references and target-empty checks passed. Its warning concerns the expected absence of PG-5 application CRUD/sequence grants; PG-5 Apply explicitly grants only the enumerated table/sequence privileges and verifies forbidden privileges remain absent.

PG-5.2–PG-5.6 are implemented in this patch. Their live apply, runtime acceptance and independent VerifyOnly remain pending until executed on the Windows host. PG-5 is not complete until all those host gates pass.
