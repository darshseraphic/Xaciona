# PG-10 – COMPLETED – ENGINEERING: Representative Data Rehearsal

**Status** **COMPLETED – ENGINEERING** for the captured source scope. The
snapshot had one account and one group. It contained no populated messaging,
file, poll or TOTP ciphertext records. Production cutover remains unauthorized.

## Canonical WP-7 owner procedure

WP-6 delivered intake tooling. WP-7 was subsequently accepted within the documented source scope. The closure review below records the limited populated coverage and TOTP limitation. This procedure applies to a separately authorized future rehearsal. Production cutover remains unauthorized.

Run from the repository root in a dedicated PowerShell session on the approved Windows host. Keep all data, evidence and keys in a protected local, non-Git, non-synchronized workspace with owner-approved encryption. Do not send secrets or data to chat. The tool checks local fixed-volume DACLs and rejects reparse points and unexpected access; the owner must verify effective access, encryption and synchronization policy.

### 1. Capture, only when separately authorized

The owner or authorized operator stops every application and background writer and verifies the shared database/storage consistency boundary. For WAL mode, verify a successful checkpoint and clean shutdown with no WAL, SHM or journal sidecars. Record the actual result and boundary in the protected [quiescence receipt](templates/pg10-quiescence-evidence.example.json). Pin its SHA-256 and the quiesced source SHA-256 in the separate [capture authorization](templates/pg10-quiesced-capture.example.json). Keep writers stopped until capture completes. The tool checks attestations and hashes; it cannot prove all writers stopped.

Set the following variables to approved absolute paths. `$Capture` must be a new directory under `$ProtectedRoot`. `$CaptureAuthorization` is the separately approved capture manifest.

```powershell
$Python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $Python -m scripts.database.pg10_representative capture-quiesced --protected-root $ProtectedRoot --authorization $CaptureAuthorization --output $Capture
if ($LASTEXITCODE -ne 0) { throw 'Capture blocked; preserve partial output for owner review' }
```

If an already captured handoff is supplied, start at step 2. Do not reuse a partial capture. A successful capture writes `capture.json` last. The database and both storage trees are checked against their recorded inventories.

### 2. Review and authorize the offline handoff

Use the [offline authorization template](templates/pg10-wp6-authorization.example.json), whose filename is historical. The owner supplies `$Authorization` as a protected file and `$Run` as a new directory under `$ProtectedRoot`. Pin the capture manifest SHA-256, boundary ID, captured database SHA-256, and exact `officechat.db`, `files` and `uploads_tmp` paths. Record the approved application build and expected schema fingerprint after reviewing the schema and migration ledger against the approved reference.

Approve `verify_capture`, `snapshot`, `validate`, `storage_inventory`, `prepare_migration_copy` and `target_preflight` for preparation. Supply an explicitly disposable PostgreSQL 18 database, loopback port, cluster system identifier, pinned CA and hostname-valid certificate. Provision the least-privilege roles and empty expected schema separately. Supply the migrator credential through the approved local secret mechanism as `XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD`. Do not place credentials in commands or manifests. Remove inherited libpq `PG*` settings from this session using the approved process.

For execution, the owner must separately approve `execute_migration`, `stage_original_keys` and `runtime_synthetic_probes`, with the original-key access reference and protected key bundle directory. Supply `audit.key`, `rate_limit.key` and `totp.key` only through the approved local mechanism. Provide `XACIONA_REPRESENTATIVE_APP_PASSWORD` through that mechanism as well. Supply a separate protected recovery directory. Capture approval grants none of these permissions. Approvals must be current and bound to the exact source and target.

### 3. Prepare

```powershell
& $Python -m scripts.database.pg10_handoff prepare --protected-root $ProtectedRoot --authorization $Authorization --capture $Capture --run $Run
if ($LASTEXITCODE -ne 0) { throw 'Preparation blocked; review protected evidence' }
```

`prepare` wraps capture verification, SQLite backup to a new protected run, schema/storage validation, migration-copy preparation and read-only PostgreSQL preflight. It does not authorize database writes. If schema review blocks preparation, the owner reviews the protected inventory against the approved build, updates the authorization only after review, and selects a fresh run directory. The preparation receipt binds the complete authorization file. Any subsequent change requires a fresh preparation.

### 4. Execute only after separate owner approval

```powershell
# Run only with the owner's explicit migration, key-staging and probe authorization.
& $Python -m scripts.database.pg10_handoff execute --protected-root $ProtectedRoot --authorization $Authorization --capture $Capture --run $Run
if ($LASTEXITCODE -ne 0) { throw 'Execution blocked; preserve the disposable target and journal' }
```

`execute` rechecks the protected inputs and exact target, then invokes the existing PG-4 through PG-7 engine in a sanitized child process. It stages approved keys and storage, reconciles data, checks cryptographic continuity and sequences, and runs guarded synthetic runtime probes. A failed attempt requires a fresh disposable target and run. Review the protected journal and reconciliation reports. Never point the synthetic launcher at representative data.

### 5. Recovery and acceptance

The handoff checks the recovery destination but does not perform a complete restore. Separately authorize and verify database, paired storage and original-key restoration into a distinct protected disposable environment using the [recovery procedure](PG10-APPLICATION-RECOVERY-REPORT.md). `recovery_inventory` requires its own permission and binds all inventory inputs to the approved recovery directory. An inventory result is not a restore result.

Review [reconciliation](PG10-REPRESENTATIVE-DATA-RECONCILIATION.md) and classify every discrepancy, preserving the five PG-6 historical exclusions. Keep all evidence protected. Owner acceptance requires actual cryptographic, runtime and recovery results. PG-9.4 and PG-9.6 remain separate gates. No step authorizes production cutover.

## Command boundaries

`pg10_representative` exposes the underlying intake operations. Use `capture-quiesced` only for the separately authorized capture above. The `pg10_handoff prepare` and `execute` commands are the authoritative orchestration wrappers for the offline handoff. Their internal `_worker` and `_runtime` commands are not operator entry points.

## WP-12 closure review

The configured local SQLite path matches the authorized capture source. The capture, quiescence receipt and offline authorization share the same boundary and source checksum. The snapshot and manifest checksums and both paired-storage inventories match. The capture recorded a completed checkpoint and writer checks. This establishes the captured configured source, not the identity or configuration of an independently deployed application worker.

The snapshot passed SQLite integrity and foreign-key checks. The source contains 34 tables, including its migration ledger, with 33 application tables mapped. Counts describe the source before synthetic runtime probes.

| Source tables | Rows per table | Evidence scope |
|---|---:|---|
| groups, members, users | 1 each | Populated account and membership migration |
| security_audit_chain_state, security_audit_checkpoints | 1 each | Populated chain state and checkpoint, no event history |
| security_state | 2 | Populated key and bootstrap markers |
| server_settings | 3 | Populated settings |
| xaciona_schema_migrations | 1 | Source migration ledger |
| blocked_users, conversation_user_state, group_member_events, join_requests | 0 each | Empty relationship tables |
| messages, message_reactions, message_reports, message_stars, message_user_deletions, message_user_hidden | 0 each | Empty messaging tables |
| files, uploads, file_upload_approval_requests, polls, poll_options, poll_votes | 0 each | Empty file and poll tables |
| login_challenges, sessions, user_settings, privacy_exceptions | 0 each | Empty account state tables |
| rate_limit_buckets, security_audit_alerts, security_audit_events, security_events, security_verification_grants, totp_recovery_codes | 0 each | Empty security history and recovery tables |

No enabled, pending or encrypted TOTP records were present. Original TOTP decryption is **not applicable to this snapshot**. The disposable replacement tested synthetic enrollment only. The configured application can create a key on first use, but the production key is absent and the current data directory inherits sandbox read access. Secure future provisioning remains an owner-controlled task. Establish the runtime identity and restricted storage before provisioning and backing up a production key.

The PG-7.5 marker authenticates the database **name in the local staging descriptor** using the audit key. It contains no cluster identifier and the startup guard compares the marker to the descriptor, not the live connection. The existing PG-11 restore copies these files and verifies the restored database identity and chain separately. The recovered marker signature verified and still names the original target. A different cluster alone requires no marker change under this format. A different database name needs a new verified release if the marker is to attest that name. The previous recovery did not demonstrate that release. Keep the independent restore identity check mandatory and do not use the marker as proof of live database identity.

WP-5 synthetic evidence covers populated security events, TOTP decryption and negative security cases. WP-4/10 synthetic evidence covers populated messaging, files and polls. These complement the empty-table checks and do not establish populated representative-data coverage. The five historical PG-6 exclusions remain in force. WP-7 is accepted with documented source scope for the captured data, with future production key provisioning and independently rebound recovery release still outstanding where required by the deployment procedure.
