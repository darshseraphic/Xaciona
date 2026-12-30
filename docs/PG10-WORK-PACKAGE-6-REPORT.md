# XACIONA Work Package 6

This historical report covers intake tooling. Representative execution belongs
to WP-7 and remains blocked pending the protected owner handoff. Follow the
[canonical WP-7 procedure](PG10-REPRESENTATIVE-DATA-REHEARSAL.md).

## A–D. Status, source and implementation

**Blocked for representative execution.** Production cutover remains unauthorized. The current process resolves the configured candidate to the application data directory's `officechat.db`. No production SQLite file, staging or production PostgreSQL database, or real key was opened. The running service's configuration and application version remain unverified. No owner-authorized offline copy, key-access approval or disposable target identity was supplied.

The working-tree baseline was recorded before edits in `artifacts/pg10-wp6-baseline/`. It contains status, tracked and staged patches, untracked paths and file hashes. Existing changes were preserved. Five baseline files changed for WP-6.

- `.gitignore` excludes local WP-6 evidence.
- `tools/database_migration/pg7_synthetic_windows.py` permits strict DACL inspection without the synthetic sandbox-read exception. It changes no ACL.
- `tools/database_migration/pg4_runtime_acceptance.py` and `pg5_runtime_acceptance.py` use synthetic-only selectors when representative mode is explicitly enabled. PG-6 shares the PG-5 selector.
- `docs/POSTGRESQL-MIGRATION-ROADMAP.md` records the WP-6 status.

New files include `tools/database_migration/pg10_representative_intake.py`, `pg10_runtime_fixture_guard.py`, `scripts/database/pg10_representative.py`, their two focused test files, the blank authorization template and the three companion WP-6 documents.

The intake requires an owner-attested protected offline copy, rejects the configured live path and checks the pinned hash. It creates a consistent read-only snapshot, inventories schema and storage, prepares the existing PG-5 compatibility copy, and supports read-only pinned-target preflight and mapped-row reconciliation. Recovery inventory verifies protected archive and storage checksums without opening keys. These tools do not execute migrations or restore a database.

## E–H. Execution, reconciliation and recovery

| Check | WP-6 result |
|---|---|
| PG-4 through PG-7 migration | Not executed, source and target authorization unavailable |
| Row, key, foreign-key, index and sequence reconciliation | No representative result |
| Audit chain, rate key and TOTP continuity | Not verified, key access not authorized |
| Application runtime and restart | Not executed |
| Database, storage and key recovery | Inventory preparation only, no restore |

The WP-4 and WP-5 synthetic results remain historical. WP-5 reported 33/33 tables, 53 foreign keys, 73 indexes and 12 sequences verified, with 985 full regression tests passed and 6 skipped. No synthetic migration was repeated in WP-6.

## I–J. Tests

The final focused isolated run passed **74 tests, 1 warning**, in 2.07 seconds. It covered the new intake and selector tests plus existing PG-10, PG-5 runtime, PG-6 and PG-7 evidence tests. The warning was the existing Starlette/httpx deprecation. No live PostgreSQL integration test or full regression suite was run in WP-6. The final log and JUnit XML are retained under `artifacts/pg10-wp6-tests/20261229T183735Z-f02e1abc/`.

The unit tests use synthetic temporary data. Windows DACL enforcement was stubbed in these tests, and live TLS, key custody, PostgreSQL identity and runtime behavior still require host verification.

## K. Security and remaining defects

No live settings, services, ACLs, certificates, retention policy, backups or operational databases were changed. The protected-root check cannot independently prove encryption, absence of cloud sync or the identity of the deployed service. Owner attestations and host verification remain mandatory.

The synthetic launcher cannot safely be reused unchanged for representative data. The existing PG-7 key bootstrap and staging-pairing flow needs owner-approved key references and a reviewed protected workspace. Synthetic runtime fixture provisioning and cleanup around phase gates remain operator-controlled. The new selector is opt-in and cannot protect a probe launched without representative mode. Do not run unguarded probes against representative data.

Any schema drift, new missing payload, unexpected setting or failed cryptographic check requires investigation and owner disposition. The five PG-6 historical payload waivers remain unchanged.

## L. PG-9.4 operator dependencies

PG-9.4 remains blocked. Review [the readiness audit](PG94-READINESS-AUDIT-20261229.md) and [operational runbook](PG94-OPERATIONAL-ACCEPTANCE-RUNBOOK.md). Resolve or explicitly approve the service identity and ACL findings, verify the actual health endpoint and approved alert receiver, establish verify-full PostgreSQL TLS, approve retention and verify scheduled enforcement, complete capacity and eight drill checks, then obtain OA-6 sign-off.

For read-only evidence collection on the approved Windows host, from the repository root run

```powershell
.\scripts\database\windows\Invoke-PG94OA1-ReadOnly.ps1
.\scripts\database\windows\Invoke-PG94OA1FollowUp-ReadOnly.ps1
```

Review the generated local reports and exact identity/ACL deviations. The follow-up may require elevation for visibility. These collectors do not remediate the host. Once the operator has approved the isolated staging target, health endpoint, alert delivery and policy inputs, follow the runbook for

```powershell
.\scripts\database\windows\Invoke-PG94BulkAcceptance.ps1 -DatabaseHost 127.0.0.1 -DatabasePort $ApprovedPort -DatabaseName $ApprovedDatabase
```

The bulk run can deliver a real test alert. Do not run it without receiver and staging authorization. Expect incomplete status until all required evidence passes. Only the authorized operator may record final approval using `-OperatorSignoff` and `-ApproveFinal` after review. Neither command authorizes cutover.

## M–N. Roadmap and next unit

PG-3 through PG-5 and PG-7 through PG-9.3 remain historically accepted. PG-6 remains historically accepted with five payload exclusions. PG-9.4 is blocked. PG-9.5 and PG-9.6 have not started and remain gated. PG-10 preparation is in progress, with representative rehearsal blocked and cutover unauthorized. PG-11 has historical recovery groundwork and remains incomplete. PG-12 is deferred.

The next unit is owner-authorized offline intake and protected target preparation, followed by the existing PG-4 through PG-7 apply/verify sequence, real reconciliation, synthetic-account runtime checks and paired application recovery. Use the [rehearsal procedure](PG10-REPRESENTATIVE-DATA-REHEARSAL.md), [reconciliation criteria](PG10-REPRESENTATIVE-DATA-RECONCILIATION.md) and [recovery procedure](PG10-APPLICATION-RECOVERY-REPORT.md). Resume PG-9.4 separately. No production operation is authorized by this report.

