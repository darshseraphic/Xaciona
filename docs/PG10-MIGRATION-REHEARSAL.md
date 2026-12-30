# PG-10 disposable migration rehearsal

## Backup inventory

Use `backup-inventory` with `--backup`, `--report` and optionally `--expected-sha256` to inventory an authorized custom-format archive. Checksum equality verifies bytes against the supplied digest. The synthetic runner separately restores a new dump into a second disposable database. Filesystem and key restoration require separate verification.

Production cutover remains unauthorized. PG-9.4 is blocked and PG-9.5/9.6 remain outstanding. This procedure uses newly created disposable infrastructure and synthetic data.

## Reproduce the synthetic run

Install PostgreSQL 18 binaries, OpenSSL and the project Python dependencies. Choose a new output directory inside the workspace. The runner creates a private cluster on a random loopback port with SCRAM authentication and a synthetic TLS certificate. It checks the cluster data directory before provisioning, verifies the selected database identity and stops its own cluster in `finally`.

```powershell
.\.venv\Scripts\python.exe scripts/database/pg10_disposable_rehearsal.py --run --output artifacts/pg10-wp4-live-new --pg-bin 'C:\Program Files\PostgreSQL\18\bin' --openssl 'C:\Program Files\OpenSSL-Win64\bin\openssl.exe'
```

The runner retains the new cluster, synthetic databases, TLS key and reports. Keep this directory private and outside Git. The runner never connects to an existing cluster or changes a Windows service. No password is printed. A stopped cluster is retained for inspection.

The runner executes the existing PG-4, PG-5 and PG-6 migrations and runtime checks. It exercises three users, a group, memberships, messages, a file payload and a poll with a vote. PG-7 security tables contain no representative security history in this fixture. PG-7 key and audit-chain migration acceptance therefore remains unproven in this rehearsal.

The PG-6 historical preflight expects restricted audit-table privileges. The harness temporarily removes the newer PG-7 grants in its own cluster and restores the original grants immediately after PG-6 verification. This compatibility window is for the synthetic harness only. It requires a separately reviewed plan for any operator-run rehearsal.

## Prepare an authorized copy

Use a synthetic source or an explicitly authorized **copy** of SQLite and its associated storage. Never point these commands at the live production database. Keep the source, destination storage and reports in separate protected directories. Use SQLite backup tooling for a consistent live copy, including WAL state. Obtain separate authorization for production data and key copies.

```powershell
.\.venv\Scripts\python.exe scripts/database/pg10_rehearsal.py snapshot --source <authorized-copy.db> --source-kind authorized-copy --destination <new-raw-snapshot.db> --report <new-inventory.json>
.\.venv\Scripts\python.exe scripts/database/pg10_rehearsal.py prepare --source <new-raw-snapshot.db> --source-kind authorized-copy --destination <new-migration-snapshot.db> --report <new-prepared-inventory.json>
```

Both commands open their source read-only and require new destinations and reports. `prepare` adds the PostgreSQL schema default for the legacy `messages.deleted_for_everyone` column only when absent. The application uses `message_deleted_at` for deletion state. No historical deletion state is inferred. Preserve the raw snapshot and review the transformation report.

## Target and migration

Provision a new PostgreSQL 18 database with the approved schema, roles and migration ledger. Select a literal loopback address and a unique `xaciona_pg42_rehearsal_<8-32 lowercase letters or digits>_test` name. Require a trusted CA, hostname verification and the dedicated migrator identity. Supply `XACIONA_REHEARSAL_PASSWORD` through a protected process environment. Never put it in commands or reports.

```powershell
.\.venv\Scripts\python.exe scripts/database/pg10_rehearsal.py preflight --host 127.0.0.1 --port <port> --database <rehearsal-name> --ca-file <trusted-ca> --report <new-preflight.json>
```

The gate checks identity, server version, read-only mode, owner role, migration ledger, required schema objects, application role restrictions and initial emptiness. It records catalog constraints and indexes for review. It checks existing foreign-key validation but does not prove every expected constraint definition is present. Compare the catalog against the approved schema before import.

Run the existing PG-4 through PG-7 tools in their documented prerequisite order against the explicitly selected disposable database. Keep every apply and verify report. Run PG-6 against disjoint storage roots and verify the five historical exclusions by identity when applicable. Preserve the original cryptographic keys for PG-7 and TOTP continuity. Use the PG-10 setting copy for `storage_limit_gb` only after the referenced user is present.

```powershell
.\.venv\Scripts\python.exe scripts/database/pg10_rehearsal.py migrate-setting --apply --snapshot <migration-snapshot.db> --host 127.0.0.1 --port <port> --database <rehearsal-name> --ca-file <trusted-ca> --report <new-setting-report.json>
.\.venv\Scripts\python.exe scripts/database/pg10_rehearsal.py reconcile --snapshot <migration-snapshot.db> --session-cutoff <PG-4-snapshot_cutoff_epoch> --host 127.0.0.1 --port <port> --database <rehearsal-name> --ca-file <trusted-ca> --report <new-reconciliation.json>
```

Stop on any blocked result. The setting copy inserts only when absent and rejects conflicting values. An interrupted phase requires its existing verify-only procedure and a review of committed state. Do not rerun an apply blindly. File publication is individually verified and may leave a partial artifact after interruption; inspect it before retrying. PG-4 and PG-5 transactions roll back on failure. PG-6 storage publication and database commits have separate recovery boundaries.

## Performance observations

PG-4 uses bounded batches of at most 100 rows or 4 MiB. PG-5 maintains dependency ordering and restores nullable message references. PG-6 streams payloads in 4 MiB chunks and verifies hashes. PG-10 reconciliation uses server-side cursors and bounded aggregate digests. The synthetic run records elapsed time and parent peak working set in `run.json`. This small fixture cannot establish production throughput, peak child memory, retry behavior under load or index-build duration. Measure these on an approved representative copy before changing batch sizes or introducing concurrency.
