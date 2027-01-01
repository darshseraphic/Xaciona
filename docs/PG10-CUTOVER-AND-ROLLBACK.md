# PG-10 – COMPLETED – ENGINEERING: Production Transition Preparation

**Status** **COMPLETED – ENGINEERING** for the documented disposable rehearsal
and cutover controls. Production cutover is **NOT AUTHORIZED**. The WP-7 capture
was accepted within its limited source scope, as recorded in the
[closure review](PG10-REPRESENTATIVE-DATA-REHEARSAL.md#wp-12-closure-review).

## Owner authorization record validation

The current command also requires `--snapshot`, `--plan` and
`--claim-directory`
to bind the actual file hashes and single-use claim registry. The record needs
a canonical UUID `authorization_id`, `snapshot_sha256`, `plan_sha256` and
`approval.binding_sha256` computed with `authorization_digest`. The protected
record, identities, evidence, snapshot and claim directory must be independently
controlled by the authorized owner. The digest alone cannot authenticate an owner.

    python -m scripts.database.pg10_cutover authorization-check --record $Record --identities $Identities --evidence-root $EvidenceRoot --snapshot $Snapshot --plan $Plan --claim-directory $ClaimDirectory

Use `authorization-claim` with the same arguments to atomically consume a record.
Both commands return `production_execution_authorized=false` and perform no cutover.

The offline check uses an identities file containing `source` with `instance_id` and `database_id`, and `target` with `database`, `host`, `port` and `system_identifier`. The record repeats these identities, has `version` 1, a timezone-aware `window_start_utc` and `window_end_utc`, and an `approval` with `decision=go`, `owner`, `reference` and `approved_at_utc`.

Each `evidence` entry for `wp7`, `pg94`, `pg95`, `pg96`, `backup`, `recovery` and `rollback` contains a relative `file`, `sha256`, `reference`, `verified=true`, `source` and `target`. Each referenced sanitized JSON receipt repeats its `kind`, `reference`, `source` and `target` and carries the respective status `accepted`, `accepted`, `accepted`, `go`, `verified`, `verified` or `approved`. Owners must authenticate the record and receipts independently in protected storage. The check verifies bindings and hashes and never authorizes or executes production operations. A validated record alone cannot authenticate an owner.

**Cutover is unauthorized.** These steps require a separate owner-approved change window after PG-9.4, PG-9.5 and PG-9.6 acceptance. No production operations were performed in Work Package 4.

## Inventory and dependencies

The workspace configuration resolves SQLite to `<XACIONACHAT_DATA>/officechat.db`, with legacy `XACIONA_DATA` and `OFFICECHAT_DATA` fallbacks and default `data/officechat.db`. The workspace contains `data/officechat.db`. The production operator must confirm the deployed effective path, service identity and any environment overrides. This work inspected file metadata only.

Inventory the database and its WAL state, `files/`, `uploads_tmp/`, `audit.key`, `rate_limit.key`, `totp.key`, deployment configuration, PostgreSQL role grants, certificates, connection pool capacity and the application version. Keys and data must stay paired and protected. Active upload fragments require explicit disposition. Preserve the five PG-6 historical payload exclusions by exact identity where applicable. Obtain owner approval for any copied data and restrict access to the rehearsal workspace.

## Go/no-go checklist

Use the [owner review worksheet](templates/PG10-GO-NO-GO-REVIEW.md) to collect
the protected evidence and record the separate go/no-go decision.

- Owner accepts PG-9.4 host evidence, PG-9.5 load/soak and PG-9.6 consolidated acceptance.
- Security approves TLS hostname verification, certificate trust, least-privilege roles and key continuity.
- Operations confirms the maintenance window, service shutdown/startup procedure, operator identities, monitoring and rollback authority.
- A representative isolated rehearsal passes strict reconciliation, file hashes, audit-chain and TOTP verification, constraints, sequences and runtime acceptance.
- A verified restorable final SQLite backup and paired storage/keys exist. A verified PostgreSQL recovery path is available. Owners approve backup frequency, retention, RPO and RTO separately.
- Confirm a verified production destination and a separately approved production migration procedure. The PG-10 rehearsal tools deliberately reject production targets.
- Record explicit owner go/no-go approval. Any unresolved discrepancy or missing approval means no-go.

## Proposed cutover sequence

1. Enable maintenance mode and stop incoming writes, including background workers.
2. Stop the application and verify all writers are quiesced.
3. Take and verify the final consistent SQLite backup and paired storage and keys. Preserve the original.
4. Establish final synchronization from the quiesced source using the approved procedure. Account for every change since rehearsal.
5. Verify PostgreSQL identity, schema, roles, ledger, indexes and constraints.
6. Apply the approved migration in dependency order, preserving identifiers and cryptographic material.
7. Reconcile counts, keys, values, references, payload hashes, sequence state and security continuity. Stop on discrepancies.
8. Only after explicit approval, change the backend configuration and start the application.
9. Verify health, authentication, messaging, file access, security auditing and pool behavior. Record the first PostgreSQL write and monitor the change window.
10. Release maintenance mode only after the operator accepts the results.

## Rollback boundaries

Before PostgreSQL accepts application writes, stop the application, verify SQLite and its paired files and keys remain unchanged, and obtain approval to restore the SQLite configuration and restart. Preserve PostgreSQL evidence for investigation.

After the first PostgreSQL write, switching back can lose committed changes. Quiesce writers, preserve both systems and their logs, identify the divergence, and require an owner-approved reconciliation or recovery plan before restarting. No dual-writer is implemented. Do not discard PostgreSQL writes or delete the original SQLite database.

## Executable controls

`python -m scripts.database.pg10_cutover plan` lists the ordered steps and required evidence checks. `evaluate --receipts <protected-json>` validates the ordered receipt hashes, target identity and required checks. Each receipt names `step`, `target`, `evidence`, `sha256` and `approval_reference`. The evidence JSON contains the same `step` and `target`, `status` set to `passed`, and a `checks` object with the required boolean values. The outer JSON contains `target` and `receipts`. These records require independent operator verification. The evaluator never grants production authorization or changes configuration.

`python -m scripts.database.pg10_cutover rollback --traffic-state unknown` returns a conservative recovery decision. A SQLite restore is eligible for owner approval only when traffic is verified never started and the application, snapshot and paired state are verified. Once startup can admit writes, record the boundary before startup and treat uncertain write state as potentially divergent.

The synthetic `pg10_disposable_rehearsal --run --security` workflow exercises source maintenance and shutdown, consistent snapshot preparation, target identity and schema checks, PG-4 through PG-7, reconciliation, projected sequence checks, backup/restore and startup against the migrated target. Its journal records completed stages and failures. A failed attempt requires investigation and a fresh verified target. Production service control and configuration changes remain operator-controlled and require separate authorization.

Authorization validation requires distinct accepted PG-9.4 and PG-9.5 receipts, a PG-9.6 GO receipt, WP-7 acceptance and verified backup/recovery and approved rollback receipts. All must bind to the exact source and target. The approval digest binds the record, but cannot authenticate an owner. Independently verify the owner and receipts through the protected approval process. Validation and claiming a record never execute cutover.
