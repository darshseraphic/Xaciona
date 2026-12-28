# XACIONA PostgreSQL Migration Roadmap — PG-3 to PG-12

**Last updated:** 28 December 2026 (Asia/Kolkata)  
**Current phase:** PG-9 — SQLite-to-PostgreSQL migration utility and operational readiness  
**Production cutover:** Not authorized. SQLite remains the production source of truth.

## Roadmap overview

| Phase | Scope | Priority | Status |
|---|---|---:|---|
| PG-3 | PostgreSQL schema and migration infrastructure | Critical | **Complete — staging accepted** |
| PG-4 | Authentication and account-management migration | Critical | **Complete — staging accepted** |
| PG-5 | Messaging, groups and conversation migration | Critical | **Complete — staging accepted** |
| PG-6 | File management, polls and attachment migration | High | **Complete with documented PG-6.3 waiver:** five unavailable historical file payloads were not transferred; metadata and message relationships were preserved. Exact missing identities are reconciled in PG-9.3. |
| PG-7 | Security Layers 2–6 database migration | Critical | **Complete — staging accepted** |
| PG-8 | Connection pooling and database optimization | High | **Complete — staging accepted** |
| PG-9 | SQLite-to-PostgreSQL migration utility and operational readiness | Critical | **In progress — PG-9.1, PG-9.2 and PG-9.3 accepted; PG-9.4–PG-9.6 remain** |
| PG-10 | Full regression testing and production cutover | Critical | **Not started; cutover not authorized** |
| PG-11 | PostgreSQL backup and recovery management | High | **Separate follow-on phase; PG-9.3 staging restore proof is not the full PG-11 operating model** |
| PG-12 | SQLite legacy-mode retirement (optional) | Medium | **Deferred / optional** |

## PG-9 detail

| Subphase | Scope | Status |
|---|---|---|
| PG-9.1 | Cross-system evidence, migration ledger, schema/integrity checks, drift inventory and scoped administrator operations | **Accepted.** Historical report `PG91-cross-system-20261225-193939-661-c8d93baf8f.json` recorded version `0005` at its generation time. |
| PG-9.2 | Full application runtime acceptance on a generated disposable PostgreSQL clone using `xaciona_app` | **Accepted.** 22 passed, zero failures/errors/skips; disposable clone verified migrations `0001`–`0008`; zero known runtime gaps. |
| PG-9.3 | PostgreSQL backup/restore, key and durable-data continuity, historical PG-6 waiver identity reconciliation, controlled pool recovery | **Accepted.** Final backup/restore report `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json` returned `passed`; restart report `PG93-restart-drill-20261228-110915-809-ce094c86da33.json` returned `passed`. |
| PG-9.4 | Operational readiness: service health, credential lifecycle, monitoring, alerts, diagnostics, capacity and runbooks | **Next — planned** |
| PG-9.5 | HTTP/WebSocket application load and soak testing | Planned |
| PG-9.6 | Consolidated PG-9 acceptance and migration closure | Planned |

## PG-9.2 accepted runtime evidence

The accepted run used `xaciona_pg42_test` as the read-only source baseline at migrations `0001`–`0006`. The disposable clone `xaciona_pg92_runtime_c0ea858d9c84_test` received migrations `0007` and `0008` transactionally as `xaciona_migrator`; FastAPI runtime tests ran as `xaciona_app`. The suite passed **22 tests, 0 failures, 0 errors, 0 skips** and reported no known runtime gaps. The final clone ledger was `0001`–`0008`, with no pending migrations. Staging and production SQLite were not modified; the disposable database and temporary files were removed.

## PG-9.3 accepted recovery evidence

The accepted run backed up and restored the staging `xaciona` schema into a generated disposable database. The custom-format backup was **762,905 bytes**, SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`. It restored **34 tables** with no table-count differences. Source and restore migration ledgers matched exactly at `0006` (six applied migrations; zero mismatch). Application registry migrations `0007` and `0008` remained pending on staging, as expected; the source was not migrated.

The audit chain and cryptographic key markers verified; two TOTP ciphertexts decrypted. The durable-data manifest matched at three entries / 108 bytes with zero mismatches. All five current missing file IDs matched the historical PG-6.3 waiver identity manifest; unclassified missing IDs, orphaned payloads and size mismatches were all zero. The manifest contains SHA-256 IDs, not raw file IDs. The unavailable legacy payload bytes remain excluded, not recovered.

The operator-controlled restart drill passed. It proved the postmaster start time changed, PostgreSQL accepted connections, the existing application pool reconnected, a read-only query succeeded, and table-count snapshots were unchanged. The utility itself performed no service restart or database writes. Final run evidence is in `%LOCALAPPDATA%\XACIONA\PG9-Reports` and is intentionally excluded from Git.

## Next execution gates

### PG-9.4 — Operational readiness

- Define PostgreSQL health and service availability checks.
- Document connection-pool saturation, exhaustion, recovery and shutdown diagnostics.
- Monitor database disk/volume capacity, backup workspace capacity and durable file storage.
- Define credential rotation/recovery procedures without printing or committing secrets.
- Add sanitized operational alerts and incident runbooks.
- Validate Windows service identity, startup order and failure handling.

### PG-9.5 — HTTP/WebSocket load and soak testing

- Exercise representative HTTP APIs and WebSocket messaging end-to-end.
- Test concurrent users, message fanout, upload/download workflows and group activity.
- Measure latency, throughput, pool waiting, saturation, error rates and resource use.
- Run sustained soak tests and controlled failure/recovery scenarios.
- Keep all writes in an isolated test environment with disposable fixtures and verified cleanup.

### PG-9.6 — Consolidated acceptance

- Reconcile PG-9.1 through PG-9.5 evidence and report hashes.
- Recheck migration ledger, least-privilege roles, cryptographic continuity and file exclusions.
- Confirm backup/recovery and load/soak requirements are satisfied or explicitly waived with evidence.
- Produce a consolidated PG-9 go/no-go report.

## Non-negotiable migration boundaries

- Production SQLite remains the source of truth until a separate PG-10 authorization.
- `xaciona_pg42_test` is isolated staging, not production.
- Do not apply migrations `0007` or `0008` to staging merely to make its ledger match the newest application registry; the PG-9.2 runner applies them to disposable clones, and PG-9.3 validates the actual applied prefix.
- Applied migration SQL and checksums are immutable; future schema changes are forward-only.
- Keep `xaciona_owner`, `xaciona_migrator` and `xaciona_app` separated. The app role must not own schema objects or perform DDL/migrations.
- Do not grant broad table or privileged-column DML to resolve permission failures; use narrowly scoped database operations.
- Keep the five PG-6.3 unavailable payload bytes documented as excluded. The PG-9.3 SHA-256 manifest reconciles identities only and does not reconstruct those files.
- Keep credentials, keys, database dumps, temporary backup bundles and per-run reports out of source control.
- PG-9 acceptance does not switch production traffic. PG-10 requires a separate explicit authorization and controlled go/no-go review.

## Related documents

- `README.md` — project overview and current migration summary.
- `codex.md` — current AI/developer handoff.
- `docs/PG-9-ARCHITECTURE.md` — PG-9 stages, architecture and guardrails.
- `docs/PG-9.2-APPLICATION-RUNTIME.md` — PG-9.2 runtime acceptance.
- `docs/PG-9.3-DISASTER-RECOVERY.md` — restore/restart procedure and detailed results.
- `docs/PG-9.3-ACCEPTANCE.md` — concise final acceptance record.
