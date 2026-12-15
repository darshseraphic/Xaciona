# PG-4.3–PG-4.6 — Combined Authentication and Account-State Migration

**Priority:** Critical  
**Target:** Isolated PostgreSQL staging database named `xaciona_pg42_<suffix>`  
**Production cutover:** Not authorized  
**SQLite source:** Read-only throughout this phase

## 1. Purpose and combined execution model

PG-4.3, PG-4.4, PG-4.5 and PG-4.6 are delivered as one orchestrated operation instead of four separately run importers. The single Windows entry point supports dry-run, apply and verify-only. Apply inserts all five account-state table sets in one PostgreSQL transaction, verifies the data before commit, and then performs a fresh-connection post-commit verification. The wrapper subsequently runs the PG-4.6 application-role probe.

PG-4.2 has already migrated `users` and `security_state.bootstrap_completed`. This phase refuses to overwrite either and checks that the current SQLite users and bootstrap marker still match the PG-4.2 target before continuing.

## 2. Ownership and imported data

| Subphase | SQLite table(s) | Behavior |
|---|---|---|
| PG-4.3 | `join_requests` | Copy all rows and columns, including pending/denied/approved status, denial count, request-token hash, submitted profile/avatar fields, timestamps and `data_purged`. A row already marked purged remains purged; the importer never reconstructs removed content. |
| PG-4.4 | `user_settings` | Copy explicit settings rows exactly. Missing rows are not synthesized; existing application defaults remain the application's responsibility. |
| PG-4.4 | `privacy_exceptions` | Copy user/setting/excluded-user relationships exactly and enforce existing foreign keys/constraints. |
| PG-4.5 | `sessions` | Copy rows with `expires_at > snapshot_cutoff_epoch`. Preserve token hash, user/session identifiers, timestamps, user agent, IP value and CSRF token hash. Expired rows are counted as intentional exclusions and remain in SQLite. |
| PG-4.5 | `login_challenges` | Copy rows with `expires_at > snapshot_cutoff_epoch`. Preserve token hash, user, creation/expiry and attempt count. Expired rows are counted as intentional exclusions and remain in SQLite. |
| PG-4.6 | Acceptance only | Reconcile source/target data, references, bootstrap state, sequences and application-role behavior. No additional source table is imported. |

Core account profile fields (`display_name`, `bio`, avatar MIME/blob) were moved with `users` in PG-4.2. PG-4.4 does not duplicate them. Groups/messages remain PG-5; files/polls remain PG-6; recovery codes, verification grants, security events, durable rate-limit/audit data and the remainder of `security_state` remain PG-7. Redis is not used by this data migration.

## 3. Safety and security controls

- SQLite opens through the existing PG-4.1 read-only URI helper with `PRAGMA query_only=ON` and a consistent read transaction. No SQLite writes or deletion occur.
- Requires the recent, passed PG-4.1 report and the PG-4.2 **verify-only** report. Both must refer to the same SQLite filename and exact staging database and must be no more than 24 hours old.
- Requires the PostgreSQL `xaciona_migrator` session identity and transaction-local `SET ROLE xaciona_owner`; checks the target database name against the `xaciona_pg42_*` pattern.
- Uses a transaction-scoped advisory lock to serialize the combined phase.
- Confirms existing PG-4.2 users and the bootstrap marker still match the current source. Only the single matching `security_state.bootstrap_completed` row is allowed in the staging database; unrelated security state is rejected.
- Rejects target rows already present in the PG-4.3–PG-4.5 tables. Use verify-only after an apply; never repeat apply.
- Checks that tables owned by PG-5, PG-6 and PG-7 remain empty so that phase boundaries are not mixed.
- Applies all five table sets in one transaction. A constraint error, digest mismatch, bad relationship or data contract failure causes rollback of the entire batch.
- Resets the `join_requests.id` identity sequence after importing explicit IDs.
- Reconciles every imported field using deterministic, typed SHA-256 row digests, including bytea/avatar data. Reports contain only counts, boolean results and aggregate digests; never row values, user names, password hashes, token hashes, IP addresses, user agents or blob contents.
- The report records expired sessions/challenges as intentional exclusions. SQLite records are not deleted or changed.
- Redis is neither connected nor written by the migration. PostgreSQL remains authoritative.
- Every report is unique and is not overwritten. Keep reports local in the user profile; do not commit them.

## 4. PG-4.6 runtime acceptance boundary

After `-Apply` or `-VerifyOnly`, the Windows wrapper invokes the actual `app.auth_context.auth_context_from_token` function through the XACIONA application database facade with the `xaciona_app` database identity. It creates two synthetic, short-lived session rows through `xaciona_migrator`, verifies that a valid token resolves to the selected active test account, verifies an expired token is rejected, exercises account/settings/privacy/login-challenge SELECT contracts under `xaciona_app`, deletes the synthetic rows through the migrator, and verifies that the revoked token no longer resolves and no probe rows remain.

The probe reports no raw token or account identity. Probe rows are temporary test writes and are removed in cleanup. If the runtime step fails after a successful apply, the data may already be committed: do not run `-Apply` again. Resolve the issue and run `-VerifyOnly` using the original combined apply report.

This acceptance is an application session-resolver and account-query integration check, not a complete HTTP password sign-in, TOTP enrollment, recovery-code, or browser end-to-end test. Those remain covered by later application-level regression/cutover acceptance and PG-7 security migration.

## 5. Commands

Run commands from the XACIONA project root using the same Windows profile that owns the CurrentUser DPAPI credentials. PowerShell script execution may require a process-scoped bypass on a development workstation:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
```

Use the accepted host reports as prerequisites:

```powershell
$PG41 = "$env:LOCALAPPDATA\XACIONA\PG41-Preflight\PG41-preflight-20261215-172809-711-82a5b672.json"
$PG42 = "$env:LOCALAPPDATA\XACIONA\PG42-Reports\PG42-users-20261215-173522-814-bff90422.json"
```

### 5.1 Dry-run (default)

```powershell
.\scripts\database\windows\PG4-Run-AccountStateMigration.ps1 `
  -PreflightReport $PG41 `
  -UserMigrationReport $PG42
```

Expected combined data status is `ready_for_apply`. No target writes are performed. Review the `source_rows`, `eligible_rows`, `intentionally_excluded_rows` and `target_rows_before` values for all five tables. Confirm target tables are empty and all expired session/challenge exclusions are expected.

### 5.2 Apply once, only after reviewing the dry-run

```powershell
.\scripts\database\windows\PG4-Run-AccountStateMigration.ps1 `
  -PreflightReport $PG41 `
  -UserMigrationReport $PG42 `
  -Apply
```

The wrapper runs the one-transaction PG-4.3–PG-4.5 import, post-commit verification, and PG-4.6 application-role probe. It prints `PG-4.3–PG-4.6 OVERALL: PASSED` only after both the data migration and runtime probe reports pass.

### 5.3 Verify-only after apply

Use the original combined apply report produced under `%LOCALAPPDATA%\XACIONA\PG43-46-Reports`:

```powershell
$StateApplyReport = '<full-path-to-original-PG43-46-account-state-apply-report.json>'

.\scripts\database\windows\PG4-Run-AccountStateMigration.ps1 `
  -PreflightReport $PG41 `
  -UserMigrationReport $PG42 `
  -StateMigrationReport $StateApplyReport `
  -VerifyOnly
```

Verify-only compares the target against the original apply snapshot. For sessions and challenges, it uses the original cutoff and the apply report's integrity references, so rows that naturally expire after the import do not cause a false mismatch. It performs no account-state import writes, but the PG-4.6 runtime probe still creates/deletes its own temporary test sessions; its separate report truthfully records `writes_performed=true` for that probe.

## 6. Reports

The wrapper writes separate sanitized reports to:

```text
%LOCALAPPDATA%\XACIONA\PG43-46-Reports
```

- `PG43-46-account-state-<timestamp>-<nonce>.json` — dry-run/apply/verify-only data migration and reconciliation.
- `PG46-runtime-<timestamp>-<nonce>.json` — actual application-role session resolver and temporary-probe cleanup.

Reports contain counts and checks only, not credentials, tokens, user/profile data or binary fields. Treat the aggregate digests as private integrity metadata and keep the reports out of Git.

## 7. Acceptance criteria

- Dry-run reports `ready_for_apply`, no writes, SQLite unchanged, and zero pre-existing rows in the five target tables.
- Apply reports all five table groups reconciled, users/bootstrap marker still matching, FK/orphan checks clean, Argon2id password hash formats accepted and join-request sequence reset.
- The apply operation uses one PostgreSQL transaction for all PG-4.3–PG-4.5 table inserts.
- Expired sessions/challenges are counted and excluded, not deleted from SQLite.
- A fresh read-only PostgreSQL connection confirms post-commit persistence.
- PG-4.6 application-role probe resolves a synthetic valid session, rejects expired and revoked probe sessions, confirms app-role query access, and finishes with zero probe rows remaining.
- Verify-only matches the original apply report snapshot without rewriting migrated account-state rows.
- Every report says `sqlite_source_modified=false` and `cutover_authorized=false`.
- Host acceptance is not complete until the Windows runner passes against the user's actual staging database and SQLite source.
