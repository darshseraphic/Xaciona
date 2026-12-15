# PG-3.9.5 / PG-3.9.6 / PG-3.9.7 — Backend Runtime Acceptance

## Scope

This acceptance bundle adds live runtime verification for three already-implemented backend domains:

- **PG-3.9.5 — Sessions:** login-created sessions, session listing, ownership isolation, individual revocation, server-side logout verification using the original cookie, expiration, and session persistence across a complete FastAPI lifespan shutdown/restart.
- **PG-3.9.6 — Messaging:** direct-conversation creation and reuse, sender and recipient WebSocket delivery, recipient history visibility, invalid-reply transaction safety, ordering, cursor pagination, and private-conversation authorization.
- **PG-3.9.7 — Groups and polls:** group creation, membership persistence, readonly permissions, member removal, poll validation and atomic creation, single-choice vote replacement, multiple-choice selections, anonymous voter-identity protection, and non-member vote denial.

This is a **backend-only** change. It adds a runtime harness, a Windows PowerShell runner, and this document. It does not change application route implementations, database schemas, HTML, CSS, JavaScript, images, or other frontend assets.

## Files in this bundle

- `scripts/database/pg39_runtime_567.py` — live FastAPI/PostgreSQL acceptance harness.
- `scripts/database/windows/PG39-Run-RuntimeStages567.ps1` — Windows PowerShell 5.1 runner.
- `docs/PG-3.9.5-3.9.7-RUNTIME-ACCEPTANCE.md` — this document.

## Preconditions

The runner is intentionally constrained to the previously provisioned isolated environment:

- PostgreSQL Windows service: `postgresql-x64-18`
- Endpoint: `127.0.0.1:5432`
- Database: `xaciona_pg39_test`
- Runtime role: `xaciona_app`
- Application data directory: `%LOCALAPPDATA%\XACIONA\PG39-TestData`
- Existing PostgreSQL role credential: `scripts/database/windows/Xaciona.PostgreSQLCredentials.psd1`, loaded through `Get-XacionaProtectedCredential -RoleName xaciona_app`
- Existing administrator password: `%LOCALAPPDATA%\XACIONA\PG39-TestData\pg39-admin-credential.json`, decrypted with the current Windows user's DPAPI context

The harness performs its own configuration checks and refuses to proceed unless the database, role, endpoint, backend, and data directory match those exact values. The PowerShell runner also requires the PostgreSQL service to be running and `pg_isready` to accept connections. It does not start, stop, or restart the PostgreSQL Windows service.

Run the script from the root of the XACIONA project with the existing `.venv`, under the same Windows user account that created the DPAPI credential files. Do not run another XACIONA application/test process against this test database at the same time.

```powershell
.\scripts\database\windows\PG39-Run-RuntimeStages567.ps1
```

The runner uses process-scoped environment variables and restores their previous values when it exits. It does not persist environment changes to the user's account or machine.

## Execution model

The Python harness runs the stages sequentially in one controlled process:

1. Validates the isolated PostgreSQL configuration and test data directory.
2. Creates three uniquely named disposable non-admin accounts.
3. Starts the real FastAPI lifespan and authenticates the existing administrator using the DPAPI-protected password and the existing TOTP enrollment.
4. Runs PG-3.9.5, PG-3.9.6, and PG-3.9.7 in order.
5. Closes the first FastAPI lifespan, starts a new lifespan, and verifies that a surviving test-user session still authenticates.
6. Logs out the persisted test session, removes the disposable users, direct-message conversation, and uniquely named test group, then verifies the audit chain.
7. Writes a JSON acceptance report under `%LOCALAPPDATA%\XACIONA\PG39-TestData\reports`.

The temporary test users are inserted through the application's existing `create_user` service. All actual login, session, message, group, membership, poll, and vote operations under test use the application’s HTTP or WebSocket routes. The runner does not seed message, group, poll, or vote rows directly.

## Data and security boundaries

The harness must only be run against the isolated test database. Do not change its hard-coded database/role/data-directory guards to point at the primary `xaciona` database or SQLite.

The harness is designed to preserve:

- The existing administrator account and password credential file.
- The administrator's TOTP enrollment and recovery-code hashes.
- `audit.key`, `rate_limit.key`, and the TOTP encryption key.
- Existing audit records, rate-limit records, migration ledger, and application schema.
- The original SQLite database and primary PostgreSQL database `xaciona`.
- All frontend assets.

The administrator logs in for the test and performs a fresh password-plus-TOTP step-up verification for the protected group-creation route. This advances the administrator's TOTP replay-protection counter, as a real successful verification does. The temporary administrator session is logged out before the first FastAPI lifespan closes. The runner does not enable/disable TOTP, consume recovery codes, regenerate recovery codes, or modify the administrator DPAPI file.

The recovery-code DPAPI backup is currently absent in the user's test environment. This runner explicitly leaves that issue for **PG-3.9.8 — Security** and does not attempt remediation.

The harness creates test accounts with a `pg39_*_<run-id>` username prefix and a group named `PG39-Runtime-567-<run-id>`. Normal completion and handled exceptions trigger fixture cleanup. A forced process termination, machine shutdown, or PostgreSQL crash can interrupt `finally` cleanup; in that case, inspect the uniquely prefixed test users and group before any manual cleanup. Do not delete records by broad prefix without reviewing their IDs and ownership.

## Expected acceptance report

The report is JSON and includes the run ID, target database/role, per-stage statuses, individual checks, cleanup status, and overall status. A stage is accepted only when its complete list of checks passes. A failure in an earlier stage blocks later stages; later stages are not reported as passed merely because the harness started.

The runner's success banner is emitted only when all three subphases pass and fixture cleanup plus audit-chain verification complete successfully.

## Important limitations

This harness is a live acceptance test, not a replacement for PG-3.9.12 full regression and not a concurrency load test (that remains PG-3.9.10). It does not claim the stages have passed until run against the user's PostgreSQL 18 test database and the resulting acceptance report is reviewed.
