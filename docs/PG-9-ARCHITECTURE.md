# PG-9 – IN PROGRESS: Cross-System Acceptance and Operational Readiness

**Status** **IN PROGRESS**. PG-9.1–PG-9.3 are accepted for their recorded
staging scope. PG-9.4 is blocked, PG-9.5 awaits operational acceptance, and
PG-9.6 awaits accepted prerequisites. See the [current roadmap](POSTGRESQL-MIGRATION-ROADMAP.md).

**Historical evidence baseline:** 28 December 2026

**Historical staging status:** PG-9.1/9.2/9.3 accepted; PG-9.4 operational evidence and owner approval remained outstanding at this review. See the migration roadmap for subsequent work.
**PG-10 production cutover:** Not authorized; SQLite remains the production source of truth.

## Objective

PG-9 establishes cross-system migration evidence and operational readiness for the PostgreSQL target before the separate PG-10 production cutover decision. It does not authorize production traffic, dual writers, or SQLite retirement.

## Stages

| Stage | Scope | Status |
|---|---|---|
| PG-9.1 | Cross-system evidence, migration ledger, integrity, drift inventory and scoped administrator operations | **Accepted.** Historical report recorded ledger `0005` at its generation time. |
| PG-9.2 | Full application runtime on a generated disposable PostgreSQL clone using `xaciona_app` | **Accepted.** 22 passed, zero failures/errors/skips, migrations `0001`–`0008` on the disposable clone, zero known runtime gaps. |
| PG-9.3 | Backup/restore, crypto/durable-data continuity, PG-6 waiver identity reconciliation and controlled pool recovery | **Accepted.** Final report status `passed`; final restore and restart evidence recorded below. |
| PG-9.4 | Operational readiness: service health, credentials, monitoring, diagnostics, capacity and runbooks | **Implementation delivered for PG-9.4.1–PG-9.4.6; actual host evidence and operator acceptance remain.** |
| PG-9.5 | HTTP/WebSocket application load and soak testing | **Technical testing completed** on disposable targets; operational acceptance pending. |
| PG-9.6 | Consolidated PG-9 acceptance and migration closure | **Blocked** pending accepted prerequisites and owner sign-off. |
| PG-10 | Separately authorized production cutover | Not authorized |

### PG-9.4 subphase status

| Subphase | Scope | Status |
|---|---|---|
| PG-9.4.1 | Read-only local-staging inventory: service/server posture, role ownership, TLS observation, pool diagnostics, connection budget, locks/transactions/deadlocks, database/WAL and disk capacity, DPAPI evidence and PG-9.3 linkage | **Implementation delivered; actual Windows staging inventory and review pending** |
| PG-9.4.2 | Warning/critical thresholds, alert routing, on-call ownership and escalation | **Consolidated evaluator delivered; thresholds, live telemetry source, routes and actual delivery test need operator evidence** |
| PG-9.4.3 | DPAPI/service-account operations, credential/key ownership and rotation/recovery runbooks | **Verifier and ownership validation delivered; exact runtime identity/DPAPI verification and owner approval pending** |
| PG-9.4.4 | TLS/certificate policy, retention, audit and durable-file integrity operations | **Policy validation delivered; approved TLS scope, retention/legal-hold and integrity-review evidence pending** |
| PG-9.4.5 | Worker-aware connection budget and startup/shutdown/pool exhaustion runbooks | **Capacity/runbook validator delivered; actual worker topology, capacity evidence and runbook reviews pending** |
| PG-9.4.6 | Execute operational drills, collect evidence, close critical gaps and issue consolidated acceptance | **Drill contract and final validator delivered; eight non-destructive drills and formal acceptance pending** |

## PG-9.1 result

The accepted historical cross-system report is `PG91-cross-system-20261225-193939-661-c8d93baf8f.json`. It recorded ledger version `0005` at that point in time. A later read-only source inspection found staging at `0006`; the historical report remains unchanged and is not treated as a current ledger snapshot.

## PG-9.2 accepted runtime result

The accepted report is `PG92-runtime-20261228-095331-209-c0ea858d9c84.json`. The runner used `xaciona_pg42_test` as a read-only baseline at `0001`–`0006`, cloned it to `xaciona_pg92_runtime_c0ea858d9c84_test`, applied `0007` and `0008` transactionally as `xaciona_migrator`, and ran the application suite as `xaciona_app`.

The runtime suite passed **22 tests, 0 failures, 0 errors, 0 skips**, with zero known runtime gaps. It verified administrator account operations, registration-request cleanup, least-privilege permissions, member password/TOTP operations, member tombstoning and dependent-row cleanup. The disposable database and temporary files were removed. The report records staging and production SQLite unchanged and production cutover unauthorized.

### PG-9.2 migration boundaries

- `0006` supplies scoped administrator account deletion through `xaciona.pg9_admin_delete_account(...)`.
- `0007` supplies scoped member security operations.
- `0008` supplies scoped member account cleanup through `xaciona.pg9_member_delete_account(...)`.
- `0007` and `0008` were applied only to the disposable PG-9.2 clone; staging remained at `0006` in the accepted evidence.
- Applied migration SQL/checksums are immutable. Future schema changes must be forward-only.

## PG-9.3 accepted backup/restore and recovery result

Final recovery report: `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`. Final restart report: `PG93-restart-drill-20261228-110915-809-ce094c86da33.json`.

- Source: `xaciona_pg42_test`; restore target: `xaciona_pg93_restore_f1949fd1bc2d_test` (disposable).
- Custom-format backup: 762,905 bytes; SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`.
- Restored table count: 34; table-count differences: none.
- Source and restore ledgers matched at version `0006` with six records and zero mismatch. The current application registry is at `0008`; `0007`/`0008` remain pending on staging. PG-9.3 accepts a valid contiguous, checksum-verified staging prefix and does not migrate staging.
- Audit chain and key markers verified; two TOTP ciphertexts decrypted.
- Durable-data manifest matched (three entries, 108 bytes, zero mismatches).
- All five current missing file identities matched the five PG-6.3 operator-waiver identities. Unclassified missing IDs: zero; orphaned payloads: zero; size mismatches: zero. Raw file IDs are not included in the manifest/report. The payload bytes remain unavailable and excluded.
- The controlled restart drill verified a changed postmaster start time, PostgreSQL availability, existing pool reconnection, read-only query success and unchanged table-count snapshot. The operator performed the service restart; the drill performed no database writes and no service restart.
- Final runner result: `PG-9.3 BACKUP/RESTORE AND RECOVERY ACCEPTANCE PASSED`.

See [`PG-9.3-DISASTER-RECOVERY.md`](PG-9.3-DISASTER-RECOVERY.md) for runbook details and [`PG-9.3-ACCEPTANCE.md`](PG-9.3-ACCEPTANCE.md) for the concise acceptance record. Machine-specific reports stay in `%LOCALAPPDATA%\XACIONA\PG9-Reports` and are not committed.

## Guardrails

- For the original installation covered by this historical acceptance, SQLite remains the source until a separately authorized PG-10 cutover.
- New installations default to PostgreSQL. The historical staging results do not authorize switching an existing installation.
- No dual-writer architecture is introduced.
- The application role remains least-privileged and does not own schema objects or perform migrations/DDL.
- Applied migration checksums are immutable; schema changes are forward-only.
- Security audit history and the matching cryptographic keys must be restored as a consistent set.
- The five unavailable PG-6.3 payload bytes remain excluded; only their identities have been reconciled.
- The restart drill is operator-controlled; acceptance tooling does not restart services.
- PG-8 database-layer load tests are not HTTP/WebSocket end-to-end load acceptance.

## Next gates

1. PG-9.4: complete operational readiness, observability, service/credential runbooks, disk/capacity alerts and incident handling.
2. PG-9.5: obtain operational acceptance of the completed disposable load and soak evidence, including target and application identity binding.
3. PG-9.6: reconcile and review all PG-9 evidence, exclusions, cleanup and safety reports; publish consolidated acceptance.
4. Only after PG-9 closure may the team prepare a separate PG-10 go/no-go review. PG-10 requires explicit authorization; it is not implied by PG-9 acceptance.
