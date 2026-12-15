# XACIONA PostgreSQL Runtime Acceptance — PG-3.9.8 to PG-3.9.10

## Scope

This bundle performs backend-only runtime acceptance against the isolated PostgreSQL test database:

- Database: `xaciona_pg39_test`
- Schema: `xaciona`
- Runtime role: `xaciona_app`
- Host/port: `127.0.0.1:5432`
- Data directory: `%LOCALAPPDATA%\XACIONA\PG39-TestData`
- Connection pool: min 2, max 4, timeout 3 seconds

It uses the existing FastAPI application routes, database facade, audit implementation and test client. It does not edit, copy, build or write frontend assets. The only files added to the project by installation are this harness, its PowerShell runner and this document.

## PG-3.9.8 — Security

Acceptance checks:

1. Existing administrator login and mandatory TOTP enrollment remain healthy.
2. The administrator has a recoverable, CurrentUser-DPAPI-protected recovery-code backup.
3. A disposable standard account can enroll TOTP and receives 12 unique recovery codes.
4. Malformed TOTP values, incorrect passwords and unsupported step-up scopes are rejected.
5. Verification grants are bound to the issuing user, session and exact action scope.
6. Grants are one-use and expired grants are rejected.
7. TOTP counters and recovery codes cannot be replayed; recovery-code use decrements the unused count exactly once.
8. Global administrators cannot disable mandatory TOTP.
9. Security events persist and the tamper-evident audit chain verifies.

### Administrator recovery-code backup remediation

The earlier PG-3.9.4 setup run generated administrator recovery-code hashes but the wrapper did not successfully preserve the one-time plaintext values. The DPAPI credential file was subsequently verified to have no `recovery_codes_dpapi` property.

When the runner detects that this property is genuinely absent, PG-3.9.8 performs one replacement-code generation for the existing administrator. This requires the administrator's existing password and a fresh TOTP code, and uses the application's `account.totp.recovery.regenerate` step-up scope. The Python harness writes the twelve one-time values only to a unique short-lived file under `%TEMP%`; it never prints the values. The PowerShell wrapper restricts that file's ACL, encrypts the newline-separated values using Windows CurrentUser DPAPI, stores them in the existing `pg39-admin-credential.json`, reads the encrypted value back, validates twelve unique values and removes the plaintext handoff.

If a DPAPI recovery-code property already exists, the runner decrypts and structurally validates it and does not rotate it. If that existing protected value is unreadable or malformed, the runner stops rather than silently overwriting it.

If DPAPI protection fails after recovery-code regeneration, the plaintext handoff is retained with a current-Windows-user-only ACL and its path is reported. Preserve it and do not rerun the harness until the backup issue is resolved.

The administrator's existing password, TOTP seed and TOTP enrollment are not regenerated. The administrator's current recovery-code hashes are replaced only when the DPAPI backup is absent, because the earlier one-time plaintext set is unavailable.

## PG-3.9.9 — File operations

Acceptance checks:

1. Safe-file preflight accepts metadata without receiving file content.
2. Upload reservation is persisted and remains owner-scoped.
3. A peer cannot inspect or write another user's active upload.
4. Out-of-order chunks and incomplete finalization are rejected.
5. Chunk transfer and completion persist file metadata, sanitized name and exact blob bytes.
6. Finalized attachment is linked to a message in the intended conversation.
7. Authorized conversation members can retrieve the exact uploaded bytes; a non-member receives not-found.
8. Cancellation removes the upload reservation and temporary blob.
9. Restricted-file preflight records metadata only and does not reserve content bytes.
10. Non-admins cannot inspect the global approval queue.
11. Approval requires a fresh administrator step-up grant scoped to that request.
12. Approval matches the exact filename, size and destination, is atomically consumed once, and cannot be replayed.
13. Rejected restricted-file requests cannot be used for upload.

The restricted `.exe` test payload is inert text and is never executed.

## PG-3.9.10 — Concurrency

Acceptance checks:

1. Two separate pooled database connections contend on `BEGIN IMMEDIATE`; the second transaction waits until the first releases the PostgreSQL transaction-scoped advisory lock.
2. Four simultaneous sessions of one account replace a single-choice poll selection; the database retains exactly one final vote row for that user and poll.
3. Five simultaneous upload reservations from a dedicated fresh test account enforce `MAX_ACTIVE_UPLOADS_PER_USER`: exactly the configured maximum are accepted, and the remainder receive HTTP 429.
4. Audit-chain integrity remains verified after the concurrent transaction tests.

The upload reservation concurrency check uses a dedicated disposable user and its `General` group membership so the independent per-user upload-start rate limit exercised in PG-3.9.9 cannot mask the active-upload-cap result.

## Isolation and cleanup

The harness refuses to run unless its effective settings match the isolated database, runtime role, loopback endpoint and PG-3.9 data directory. It creates run-specific disposable accounts, one private test DM, test uploads, test file approvals and a test poll. It deletes only fixtures identified by the current run and verifies that the disposable users, test DM, uploads and files are absent afterward.

The harness preserves the existing administrator, original SQLite database, original PostgreSQL `xaciona` database, project-local data, isolated audit/rate-limit/TOTP keys, and all frontend files. It does not drop databases, change PostgreSQL roles or alter schema privileges.

The administrator recovery-code set is the sole intentional security-state change, and only occurs under the missing-backup condition described above.

## Run

From the project directory in Windows PowerShell 5.1:

```powershell
& ".\scripts\database\windows\PG39-Run-RuntimeStages8910.ps1"
```

Run as the same Windows account that owns the existing CurrentUser DPAPI credentials. PostgreSQL service `postgresql-x64-18` must already be running and accepting connections. The runner will not start or stop the service.

## Outputs

The machine-readable report is written to:

`%LOCALAPPDATA%\XACIONA\PG39-TestData\reports\PG39-runtime-8910-acceptance-<timestamp>.json`

A stage is reported as passed only when its tests pass. If administrator recovery codes were regenerated, the PowerShell wrapper finalizes the report as passed only after the CurrentUser DPAPI backup is read back and validated.

## Validation boundary

The Python harness passed syntax compilation and import checking against the supplied source snapshot. Source-snapshot tests passed locally: 61 passed across the session/account-control, TOTP/admin, security-audit/rate-limit and file-approval test modules. One unrelated offline administrator-recovery test was excluded because the supplied source archive did not contain `tools/recover_admin_2fa.py`. These are source-snapshot application tests, not live PostgreSQL acceptance; the Windows runner must produce the final machine-readable report on the user's isolated test database.
