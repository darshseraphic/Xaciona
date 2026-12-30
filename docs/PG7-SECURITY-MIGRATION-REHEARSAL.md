# PG-7 security migration rehearsal

WP-5 exercised the existing PG-4 through PG-7 tools against a newly initialized PostgreSQL 18.7 cluster on loopback with hostname-verified TLS. The source was a disposable SQLite snapshot populated by application security helpers. No operational database, service, ACL or production configuration was changed.

## Reproduce

From the repository root, use a new output directory under `artifacts` whose name begins with `pg10-wp5-`. The command creates and retains a private cluster, synthetic keys and backup files. Supply the installed PostgreSQL 18 binary directory and OpenSSL executable.

```powershell
.\.venv\Scripts\python.exe scripts/database/pg10_disposable_rehearsal.py --security --run --output artifacts/pg10-wp5-live-NEW --pg-bin 'C:\Program Files\PostgreSQL\18\bin' --openssl 'C:\Program Files\OpenSSL-Win64\bin\openssl.exe'
```

The launcher checks the new cluster's data directory before provisioning its roles or database, uses a random loopback port, and stops only that cluster in its finally block. The PG-7 disposable-port exception requires an explicit matching port, exact rehearsal database name, loopback IP and verify-full TLS configuration. Historical port checks remain in effect otherwise. The runner initializes the schema through 0002, and PG-7.6 applies through 0004 without applying later migrations.

## Fixture and execution

The fixture uses application key initialization, audit signing and retention checkpoint creation, TOTP encryption, recovery-code generation and consumption, session creation and rate-limit helpers. It includes two linked checkpoints, five retained audit events, three alerts with mixed acknowledgement state, three rate buckets, one telemetry event, three recovery codes, and three grants. It contains active and pending TOTP ciphertext. The synthetic expired audit prefix was processed by the application's retention helper before the snapshot was made.

PG-7.4 explicitly rejects active session-bound grants. An isolated in-memory copy verifies this rejection; the migrated snapshot contains expired and consumed grants. No active capability is carried across the migration boundary.

PG-7.1 preflight, PG-7.2 marker bootstrap and key provisioning, PG-7.3 rate state, PG-7.4 recovery and grants, PG-7.5 audit import, PG-7.6 hardening, PG-7.7 runtime and PG-7.8 concurrency all ran against the disposable database. Each applicable phase ran dry-run, apply and verify-only. The retention-drift reconciler was inapplicable because the freshly imported buckets matched exactly.

The latest successful evidence is in `artifacts/pg10-wp5-live-22/`. It is excluded from Git because it contains synthetic private material. See [the WP-5 report](PG10-WORK-PACKAGE-5-REPORT.md) for results and limitations.
