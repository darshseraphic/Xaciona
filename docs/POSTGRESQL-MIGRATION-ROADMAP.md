# XACIONA PostgreSQL Migration Roadmap — PG-3 to PG-12

## 2027-01-01 — Enhancement gate-readiness review

The engineering changes through `917ced0` add runtime preflight regression
coverage, bound OA-5 drill attestations and timed OA-6 approval validation.
PG-9.6 preflight and consolidation were tested with synthetic evidence.
The Windows Python 3.14.11 SQLite baseline was 1,303 passed, 17 skipped,
1 failed. The final run was 1,326 passed, 17 skipped, 1 failed. Both failed
`test_password_handoff_to_child` before pipe connection with child exit 1.
The focused gate suite passed 204 tests. CI not yet run for these commits.

PG-9.4 remains blocked, PG-9.5 operational acceptance pending, PG-9.6
consolidation pending, PG-10 cutover not authorized and PG-11 operational
policies unapproved. The disposable PG-11 rehearsal was blocked because it
generates credentials and keys, which the work plan prohibits. See the
[owner decisions](PG-OWNER-DECISIONS.md) and [host runbook](PG-HOST-RUNBOOK.md).

See the [final completion review](FINAL-COMPLETION-REVIEW.md) for the latest
engineering verification and outstanding operational decisions.

**Release default** PostgreSQL 18 is provisioned for new Windows and Compose installations. SQLite remains available explicitly. The historical operational acceptance records below apply to the original staging environment and do not authorize a production cutover or automatically transfer existing SQLite data.

**Last updated:** 29 December 2026
**Current phase:** PostgreSQL is the release default. Original operational and production cutover gates remain separate from fresh-install provisioning.
**Historical production cutover:** Not authorized for the original source installation.

## Evidence chronology and scope

The PG-9.1 and PG-9.3 historical report references below identify their original
staging runs. The WP-7 closure review records the owner-authorized capture boundary,
source and manifest checksum agreement, and the limited populated scope. Its
protected authorization, source checksum and exact target system identifier must
be checked in the protected evidence set before any future operation.

The PG-9.5 60-minute disposable run recorded 2026-12-29 21:19:50 UTC passed
218,329 operations with zero failures using eight workers. Its report SHA-256 is
`DCFEB80A58020C3158555C719A476762FD655E37A62F50B61EE687269647DEF6`.
This is technical evidence for the disposable target. It carries no production
acceptance. PG-9.4 and PG-9.5 operational approvals and the PG-9.6 consolidated
decision remain outstanding. The protected receipts must retain each target
identity and approval reference independently.

## Source merge review

- [ ] Review the source diff, migration history and tracked files for secrets or data.
- [ ] Require successful Windows and Ubuntu Python, PostgreSQL, Redis and Compose CI checks for the exact commit being merged.
- [ ] Review disposable migration and recovery results and the documented PG-6.3 exclusions.
- [ ] Keep unresolved host acceptance and owner decisions visible in the release handoff.
- [ ] Obtain normal code-review approval. A merge grants no production cutover or SQLite retirement authorization.

Production cutover additionally requires accepted PG-9.4, PG-9.5 and PG-9.6
evidence, a verified current migration and recovery set, and a separately
authenticated owner decision for the exact change window and target.

## Roadmap overview

| Phase | Scope | Priority | Status |
|---|---|---:|---|
| PG-3 | PostgreSQL schema and migration infrastructure | Critical | **Complete — staging accepted** |
| PG-4 | Authentication and account-management migration | Critical | **Complete — staging accepted** |
| PG-5 | Messaging, groups and conversation migration | Critical | **Complete — staging accepted** |
| PG-6 | File management, polls and attachment migration | High | **Complete with documented PG-6.3 waiver:** five unavailable historical file payloads were not transferred; metadata and message relationships were preserved. Exact missing identities are reconciled in PG-9.3. |
| PG-7 | Security Layers 2–6 database migration | Critical | **Complete — staging accepted** |
| PG-8 | [Connection pooling and database optimization](PG-8-POSTGRESQL-OPTIMIZATION.md) | High | **Completed — staging accepted** |
| PG-9 | SQLite-to-PostgreSQL migration utility and operational readiness | Critical | **In progress** — PG-9.1–PG-9.3 accepted, PG-9.4 blocked, PG-9.5 soak stability accepted with latency issue open, PG-9.6 pending. |
| PG-10 | Full regression testing and production cutover | Critical | **WP-10 engineering milestone accepted** — disposable migration and cutover tooling rehearsed. An owner-authorized offline WP-7 capture has now been migrated and restored with the limitations below. Production authorization remains outstanding. |
| PG-11 | PostgreSQL backup and recovery management | High | **Implemented and synthetic recovery tested** — WP-10 milestone accepted. Operational policies remain owner-controlled. |
| PG-12 | SQLite legacy-mode retirement (optional) | Medium | **Deferred / optional** |

## PG-9 detail

| Subphase | Scope | Status |
|---|---|---|
| PG-9.1 | Cross-system evidence, migration ledger, schema/integrity checks, drift inventory and scoped administrator operations | **Accepted.** Historical report `PG91-cross-system-20261225-193939-661-c8d93baf8f.json` recorded version `0005` at its generation time. |
| PG-9.2 | Full application runtime acceptance on a generated disposable PostgreSQL clone using `xaciona_app` | **Accepted.** 22 passed, zero failures/errors/skips; disposable clone verified migrations `0001`–`0008`; zero known runtime gaps. |
| PG-9.3 | PostgreSQL backup/restore, key and durable-data continuity, historical PG-6 waiver identity reconciliation, controlled pool recovery | **Accepted.** Final backup/restore report `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json` returned `passed`; restart report `PG93-restart-drill-20261228-110915-809-ce094c86da33.json` returned `passed`. |
| PG-9.4 | Operational readiness: service health, credential lifecycle, monitoring, alerts, diagnostics, capacity and runbooks | **BLOCKED** — host remediation, live evidence and operator approval remain pending. The WP-3 hard-link failures are historical. |
| PG-9.5 | HTTP/WebSocket application load and soak testing | **Soak stability accepted** for the provenance-bound 60-minute disposable run only. Higher latency remains open; broader operational acceptance is not established. |
| PG-9.6 | Consolidated PG-9 acceptance and migration closure | **Blocked** pending accepted prerequisite evidence and owner sign-off. |

### PG-9.4 subphase status

| Subphase | Scope | Status |
|---|---|---|
| PG-9.4.1 | Read-only local-staging inventory: service/server posture, role ownership, TLS observation, pool diagnostics, connection budget, locks/transactions/deadlocks, database/WAL and disk capacity, DPAPI evidence and PG-9.3 linkage | **Code and Windows runner delivered; execute on the actual staging host and retain the resulting inventory report** |
| PG-9.4.2 | Warning/critical thresholds, alert routing, on-call ownership and escalation | **Consolidated evaluator and policy template delivered; approve thresholds/routes and perform a real alert-delivery test** |
| PG-9.4.3 | DPAPI/service-account operations, credential/key ownership and rotation/recovery runbooks | **Verifier and acceptance checks delivered; run under the actual application identity and approve ownership/rotation/recovery records** |
| PG-9.4.4 | TLS/certificate policy, retention, audit and durable-file integrity operations | **Policy checks and evidence schema delivered; approve scope/retention/legal-hold policy and attach current integrity-review evidence** |
| PG-9.4.5 | Worker-aware connection budget and startup/shutdown/pool exhaustion runbooks | **Connection-budget validator and runbook starters delivered; confirm real worker topology, capacity and runbook reviews** |
| PG-9.4.6 | Execute operational drills, collect evidence, close critical gaps and issue consolidated acceptance | **Drill and final-approval evidence contract delivered; execute all eight non-destructive drills and obtain sign-off** |

## PG-9.2 accepted runtime evidence

The accepted run used `xaciona_pg42_test` as the read-only source baseline at migrations `0001`–`0006`. The disposable clone `xaciona_pg92_runtime_c0ea858d9c84_test` received migrations `0007` and `0008` transactionally as `xaciona_migrator`; FastAPI runtime tests ran as `xaciona_app`. The suite passed **22 tests, 0 failures, 0 errors, 0 skips** and reported no known runtime gaps. The final clone ledger was `0001`–`0008`, with no pending migrations. Staging and production SQLite were not modified; the disposable database and temporary files were removed.

## PG-9.3 accepted recovery evidence

The accepted run backed up and restored the staging `xaciona` schema into a generated disposable database. The custom-format backup was **762,905 bytes**, SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`. It restored **34 tables** with no table-count differences. Source and restore migration ledgers matched exactly at `0006` (six applied migrations; zero mismatch). Application registry migrations `0007` and `0008` remained pending on staging, as expected; the source was not migrated.

The audit chain and cryptographic key markers verified; two TOTP ciphertexts decrypted. The durable-data manifest matched at three entries / 108 bytes with zero mismatches. All five current missing file IDs matched the historical PG-6.3 waiver identity manifest; unclassified missing IDs, orphaned payloads and size mismatches were all zero. The manifest contains SHA-256 IDs, not raw file IDs. The unavailable legacy payload bytes remain excluded, not recovered.

The operator-controlled restart drill passed. It proved the postmaster start time changed, PostgreSQL accepted connections, the existing application pool reconnected, a read-only query succeeded, and table-count snapshots were unchanged. The utility itself performed no service restart or database writes. Final run evidence is in `%LOCALAPPDATA%\XACIONA\PG9-Reports` and is intentionally excluded from Git.

## Next execution gates

### PG-9.4 — Operational readiness (implementation delivered; host completion pending)

- Execute the guarded PG-9.4.1 inventory on the Windows staging host and review all 16 technical checks.
- Run the PG-9.4.3 DPAPI verifier under the exact application runtime identity; resolve any missing or mismatched role credentials without automatically creating or rotating credentials.
- Complete and approve the local PG-9.4 operations policy: thresholds, alert routes, escalation, credential ownership, TLS scope, retention/legal-hold, integrity-review cadence, worker topology and runbook owners.
- Perform and evidence an actual warning and critical alert-route delivery test.
- Complete all eight non-destructive PG-9.4.6 drills and the consolidated PG-9.4 acceptance review.
- Do not treat source implementation or synthetic unit-test fixtures as host acceptance.

### PG-9.5 — Soak stability accepted for the specified disposable run

- Exercise representative HTTP APIs and WebSocket messaging end-to-end.
- Test concurrent users, message fanout, upload/download workflows and group activity.
- Measure latency, throughput, pool waiting, saturation, error rates and resource use.
- Run sustained soak tests and controlled failure/recovery scenarios.
- Keep all writes in an isolated test environment with disposable fixtures and verified cleanup.

### PG-9.6 — Consolidated acceptance

The offline evidence validator is implemented in `scripts.database.pg96_acceptance`. Final acceptance remains pending. It requires owner-bound, checksum-pinned PG-9.1 through PG-9.5 reports and OA-6 sign-off. The owner sets each report's maximum age and the required soak duration. PG-9.5 disposable results require a separate operational acceptance attestation. Evidence records must remain in protected storage and their ownership must be verified independently.

Run `python -m scripts.database.pg96_acceptance preflight --manifest <protected-manifest.json>` first. Use `consolidate` only after preflight succeeds. The [blank manifest](templates/pg96-evidence.example.json) grants no approval. Each entry needs `file`, `sha256`, `max_age_seconds`, `identity` with `database`, `system_identifier` and `environment`, and `approval` with `approved`, `owner`, `reference`, `approved_at_utc`, `sha256`, `target`, `scope` and `evidence_identity` matching the entry identity. PG-9.2 and PG-9.3 identities also require `source_database` and `source_system_identifier` bound to staging. Use `staging_acceptance` except PG-9.5, which requires `disposable_technical`, `minimum_soak_seconds` and matching approval fields `minimum_soak_seconds` and `operational_acceptance=true`. OA-6 approval also binds `pg94_sha256` to the PG-9.4 report hash. The owner must independently verify legacy identities and scopes before binding them. A `go` result conveys no production authorization.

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
- `docs/development/AI-HANDOFF.md` — AI/developer handoff.
- `docs/PG-9-ARCHITECTURE.md` — PG-9 stages, architecture and guardrails.
- `docs/PG-9.2-APPLICATION-RUNTIME.md` — PG-9.2 runtime acceptance.
- `docs/PG-9.3-DISASTER-RECOVERY.md` — restore/restart procedure and detailed results.
- `docs/PG-9.3-ACCEPTANCE.md` — concise final acceptance record.

## Historical work-package records

The following records describe decisions at each milestone. The current gate review below supersedes earlier pending statements.

### WP-5 update

The [synthetic PG-7 security rehearsal](PG10-WORK-PACKAGE-5-REPORT.md) passed on disposable PostgreSQL 18.7. PG-10 preparation now includes verified security-key recovery and schema integrity evidence. PG-9.4 remains blocked pending host evidence and owner acceptance. PG-9.5 and PG-9.6 remain pending. Representative-data rehearsal and production authorization remain owner-controlled.

### WP-6 update

[WP-6](PG10-WORK-PACKAGE-6-REPORT.md) added protected offline intake, read-only target and reconciliation preparation, and synthetic-only runtime selection. Its focused tests passed. WP-7 representative execution and recovery remain blocked pending owner-authorized source, key access and a disposable target. The later WP-10 milestone passed disposable PG-9.5 technical testing. PG-9.4 and PG-9.6 acceptance remain outstanding. PG-10 cutover is unauthorized.

### WP-7 execution gate

The protected [local handoff](PG10-REPRESENTATIVE-DATA-REHEARSAL.md) now validates
capture evidence and can invoke the existing migration utilities after explicit
local authorization. Representative execution and complete recovery remain blocked
until the owner supplies the approved source, paired storage, original-key access,
disposable target, TLS references and recovery destination. The new workflow has
focused tests and has not been verified against representative PostgreSQL data.

PG-9.4 evidence now binds the live cluster identifier and requires separate
event-bound warning and critical acknowledgements from the approved test receiver.
PG-9.6 requires per-item identities and owner approval bindings. Historical
PG-9.5 technical evidence cannot establish operational acceptance by itself.
PG-9.4 remains blocked and PG-9.6 remains pending. Production cutover is unauthorized.

[WP-7](PG10-WORK-PACKAGE-7-REPORT.md) remains blocked because the protected owner handoff and verified disposable target were not supplied. No representative migration, runtime or recovery was executed. Historical acceptance and the PG-6 exclusions are unchanged.

### WP-8 host review

[WP-8](PG94-WORK-PACKAGE-8-HOST-REVIEW.md) collected read-only Windows service, ACL and disk evidence and reviewed historical recovery linkage. PG-9.4 remains blocked pending approved runtime identities, live database and TLS verification, alert delivery, policy decisions and operator sign-off. PG-9.5/9.6 remain gated. WP-7 remains separately blocked.

### WP-9 owner handoff

The [PG-9.4 acceptance register](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md#wp-9-owner-handoff) records owner decisions, gated commands, technical drills and OA-6 evidence requirements. The current shell could not refresh CIM metadata due to access restrictions. WP-8 remains the latest partial host evidence. PG-9.4 stays BLOCKED, PG-9.5/9.6 remain gated, and WP-7 awaits its independent protected handoff. No operational approvals or production cutover were granted.

### WP-10 engineering increment

The [PG-11 operations guide](PG11-BACKUP-OPERATIONS.md) describes the implemented backup manager. The disposable PostgreSQL 18 result in the local `artifacts/pg11-wp10-rehearsal-04.json` verifies encrypted backup, scheduled execution, file and key recovery, runtime, failure monitoring and point-in-time recovery. No retention schedule or deletion was approved.

The [cutover controls](PG10-CUTOVER-AND-ROLLBACK.md) now include ordered evidence validation, conservative rollback decisions and maintenance gating. The synthetic PG-10 rehearsal in local `artifacts/pg10-wp5-wp10-06/run.json` passed with migration journaling, reconciliation, sequence verification and application startup. At that milestone WP-7 awaited its protected owner handoff. Production cutover remains unauthorized.

### Disposable load evidence

All runs used PostgreSQL 18, eight concurrent users and a four-connection application pool. No application errors or unexpected socket disconnects were recorded. Database reconnection, application restart and audit verification passed.

| Duration | Successful operations | Failed operations | Load operations per second |
|---|---:|---:|---:|
| 5 minutes | 16,804 | 0 | 55.776 |
| 15 minutes | 51,085 | 0 | 56.697 |
| 30 minutes | 91,630 | 0 | 50.874 |
| 60 minutes | 218,329 | 0 | 60.630 |

The 60-minute run sampled the actual server PID and retained 3,493 resource samples with zero sampling failures. Application RSS grew by 6,860,800 bytes, maximum observed pool waiters were four, and the controlled saturation probe recovered. Group fanout p50, p95 and p99 were 16.913, 26.636 and 36.395 ms. Percentiles use the last 20,000 samples per operation. Earlier runs sampled the Windows launcher for application memory and ran alongside other engineering checks, so their resource figures and throughput are not directly comparable. No owner-approved performance thresholds were supplied.

The final isolated full regression suite passed 1,040 tests with six skipped and two deprecation warnings. Its complete output and JUnit XML are in `artifacts/pg94-regression/20261229T212108Z-28c902bb/`. The disposable PG-10 run reconciled 33 tables and verified 12 target sequences. PG-9.4, PG-9.6, representative-data acceptance and production cutover remain outstanding.

### Owner review

WP-10 is accepted as an engineering milestone. No further synthetic load, migration or backup runs are needed without a demonstrated defect. WP-7 awaits the authorized offline snapshot, paired protected storage, original-key access and verified disposable PostgreSQL target. PG-9.4 awaits host evidence and owner decisions. PG-9.6 remains pending consolidated acceptance. Execute the existing procedures when authorized inputs arrive. Production cutover requires separate explicit owner authorization.

#### WP-7 authorized disposable execution

The owner-authorized offline snapshot migrated through PG-4–PG-7 on private PostgreSQL 18.7. All 33 mapped tables and 11 security entities reconciled. Audit and rate-limit key markers, audit-chain integrity, foreign keys and 12 sequences verified. Guarded runtime probes and a separate database/storage/key restore passed after correcting the probe host allowlist and aligning the audit identity sequence after explicit-ID test writes.

The snapshot contained one account and one group, with no messages, files, uploads, polls, audit events, rate-limit buckets or TOTP recovery codes. It contained no TOTP ciphertext, and the original TOTP key was unavailable. The owner approved a disposable-only replacement key. Original TOTP continuity and representative populated messaging/file workloads remain unverified. The recovery copy retains the original signed staging marker; its signature and recovered chain were verified, but a separately re-bound recovery marker was not demonstrated. Protected evidence remains outside Git.

PG-9.4 remains blocked, PG-9.6 remains pending, and production cutover remains unauthorized. The approved source checkpoint was a one-time physical-write exception. No operational PostgreSQL target was changed.

#### WP-12 closure

WP-7 is accepted with documented source scope. The [coverage and marker review](PG10-REPRESENTATIVE-DATA-REHEARSAL.md#wp-12-closure-review) verifies the configured capture and classifies original TOTP decryption as not applicable to the empty ciphertext set. The staging marker authenticates a database name, not a cluster or live connection. Recovery identity and audit continuity were checked separately. A marker rebound to the recovery name remains unverified.

The owner selected the dedicated PostgreSQL service identity for planning. [PG-9.4](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md#wp-12-dedicated-service-decision) remains blocked pending exact change approval, runtime identity and local policy references, staging evidence and OA-6 sign-off. PG-9.6 and production cutover remain gated.
## Current programme status

- WP-7 is accepted within its documented source scope. The authorized snapshot contained one account and one group, with no populated messaging, files, uploads or polls. Original audit and rate-limit continuity passed. Original TOTP decryption was not applicable because no ciphertext existed. A separately rebound recovery marker remains unverified.
- PG-9.4 remains blocked pending approved host identity, policy, live evidence, eight drills and owner sign-off. PG-9.5 disposable technical load/soak passed; operational acceptance remains pending. PG-9.6 requires those accepted inputs.
- PG-10 engineering and disposable rehearsal do not authorize production cutover. PG-11 synthetic backup, restore and PITR passed; operational scheduling, retention, legal holds and recovery objectives require owner decisions.
- PG-12 retirement is blocked until cutover and recovery requirements are satisfied. See the [SQLite inventory](SQLITE-RETIREMENT-INVENTORY.md).

The dated milestones below retain their historical status at the time of each report. The later WP-7 and WP-12 closure sections supersede earlier blocked statements.

### Current gate review

| Gate | Implemented and tested | Operational decision |
|---|---|---|
| PG-9.4 | Partial Windows host metadata refreshed; existing tooling and disposable checks available | Blocked. Named runtime and operator identities, approved policies, live verification, alert delivery and eight accepted drills are outstanding. |
| PG-9.5 | Disposable 5-, 15-, 30- and 60-minute workloads passed | Owner accepted soak stability for the provenance-bound 60-minute run only. Higher latency remains open. |
| PG-9.6 | Offline example-manifest preflight ran and rejected missing identity and approval bindings | Blocked until actual accepted evidence and OA-6 sign-off are supplied. |
| PG-12 | [Dependency inventory](SQLITE-RETIREMENT-INVENTORY.md) reviewed | Blocked. Supported installation inventory, cutover and recovery acceptance remain unknown or pending. |

The latest OA-1 follow-up and offline OA-6 results are recorded in the
[operations register](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md#latest-read-only-host-review).
No operational approvals or production cutover authorization were inferred.

### PG-9.5 historical evidence review

The four disposable reports recorded eight workers, zero failed operations and
zero socket errors. They report successful database reconnection and
application restart. The reports include login/logout, direct and group
delivery, reconnect, polls, upload/download, history and security operations.
Their JSON does not independently bind a PostgreSQL system identifier or
application revision. Preserve the original reports and obtain an authorized
evidence binding before operational acceptance.

| Report duration | Measured load seconds | Successful operations | SHA-256 |
|---|---:|---:|---|
| 5 minutes | 300.505 | 16,804 | `2f29e8f899d1103a5c6a6556ab9835c7939cc40dc50a2ef0e7f4e8654e586cd5` |
| 15 minutes | 900.258 | 51,085 | `b05092165e56345b047b138dc200649d79b2528e4655b6209e1d732dec59119f` |
| 30 minutes | 1,800.279 | 91,630 | `27549efa43684f4d7b9ca11ad8d12533dec1d483387f2f14fd4906b61d18940a` |
| 60 minutes | 3,600.303 | 218,329 | `dcfeb80a58020c3158555c719a476762fd655e37a62f50b61ee687269647def6` |

### PG-9.5 provenance-bound soak — 2 January 2027

The new disposable 60-minute, eight-worker run passed on PostgreSQL 18.7.
It measured 3,601.138 seconds, 57,352 successful operations, zero failed
operations and zero socket errors. The checkout was clean at the start and end
on commit `cadab3a397ee713979963e7b524dce01ca5751ca`.
The report SHA-256 is
`15485e481aa9f78b6548267ff110748eaafed461c6a28115f0e03a2c3022c800`.
The original report is retained in the local `artifacts/pg95-results` directory.
On 2 January 2027 the project owner accepted **soak stability only** for this
report, commit `cadab3a397ee713979963e7b524dce01ca5751ca`, disposable database
`xaciona_pg95_load_29290dd5e4ec_test`, system identifier
`7726234536320757040`, and a 3,600-second minimum. The scoped record is in
the protected local PG9-Operations directory as
`PG95-Operational-Acceptance-cadab3a-20270102.json`.

**Open performance issue.** Compared with `wp10-8w-3600.json`, P95 history
latency rose from 268.033 to 756.867 ms, security-status latency from 35.355
to 94.168 ms, and group fan-out latency from 26.636 to 120.530 ms. The
workloads differ in send pacing and the older report lacks commit and database
provenance. The cause of the latency increases remains unconfirmed.

This decision grants no production authorization or full operational
acceptance for PG-9.6. Other gates remain unchanged.
