# PG-9.2 / PG-9.3 implementation notes

**Last updated:** 2026-12-28 (Asia/Kolkata)  
**PG-9.2:** **Accepted** — 22 PostgreSQL runtime tests passed; zero failures/errors/skips and zero known runtime gaps.  
**PG-9.3:** Tooling present; Windows/host restore and restart-recovery acceptance pending.

## PG-9.2 — accepted runtime implementation

- The runtime runner exports the `xaciona` schema and migration ledger from the staging PostgreSQL database, restores them into a generated disposable database, applies pending PG-9.2 migrations as `xaciona_migrator`, and executes FastAPI route tests using `xaciona_app`.
- The accepted run used source staging `xaciona_pg42_test` with baseline migrations `0001`–`0006`; it applied `0007` and `0008` only to disposable clone `xaciona_pg92_runtime_c0ea858d9c84_test`.
- Final disposable ledger: `0001`–`0008`, `current_version=0008`, no pending versions, migration preparation status `passed`.
- Runtime result: **22 passed, 0 failed, 0 errors, 0 skipped**. `known_runtime_gaps` was empty.
- Accepted report: `PG92-runtime-20261228-095331-209-c0ea858d9c84.json` under `%LOCALAPPDATA%\XACIONA\PG9-Reports`.
- The administrator deletion path uses `xaciona.pg9_admin_delete_account(...)` from migration `0006`; the live test verified the target account removal and matching registration-request cleanup without direct `join_requests` DELETE privilege for `xaciona_app`.
- Member self-deletion uses `xaciona.pg9_member_delete_account(...)` from migration `0008`. It wraps the immutable `0007` tombstone operation and cleans user settings, sessions, login challenges, verification grants, recovery codes, uploads, privacy exceptions and blocked-user relationships inside the scoped privileged transaction.
- The runtime tests also verified scoped member password and TOTP operations, application-role identity, and least-privilege restrictions, including no direct `user_settings` DELETE privilege.
- The operator reported **58 focused offline regression tests passed** after the `0008` changes. These supplement, but do not replace, the accepted live PostgreSQL runtime report.
- Cleanup succeeded: the generated disposable database and temporary files were removed. The report confirms that staging and production SQLite were not modified, writes were confined to the disposable target, and production cutover remained unauthorized.
- A non-blocking Starlette/httpx deprecation warning appeared during the test run; it did not affect the accepted result.

## PG-9.3 — pending host acceptance

- PG-9.3 creates a custom-format backup of the `xaciona` schema, copies the three cryptographic keys and durable `files/` tree to a protected temporary bundle, restores the database to a generated disposable target, and verifies integrity. The source remains read-only.
- PG-9.3 does not back up transient `uploads_tmp/` content.
- The five documented unavailable PG-6 historical payloads remain explicit exclusions. A count match is not sufficient to certify exact identity.
- The restart drill holds a PostgreSQL pool open across an operator-controlled restart of the local staging service. The script prompts; it never stops or restarts a Windows service automatically.
- **Before running the recovery runner, review its preconditions.** Its historical PG-9.1 evidence report records ledger `0005`, while the PG-9.2 source baseline used for the latest acceptance was `0001`–`0006`. Keep the historical report immutable and independently inspect the actual current staging ledger. Do not edit a historical report to satisfy a check.
- PG-9.2 acceptance does not constitute PG-9.3 recovery acceptance. Passing local unit tests do not replace Windows/host acceptance.
