# PG-11 – COMPLETED – ENGINEERING: Backup and Recovery Management

**Status** **COMPLETED – ENGINEERING** for the implemented backup, restore and
point-in-time recovery tooling tested on disposable PostgreSQL. Operational
scheduling, retention, recovery objectives, alerting and ownership require
separate approval. The [roadmap](POSTGRESQL-MIGRATION-ROADMAP.md) records scope.

## Owner review before operational acceptance

The following decisions require an explicit owner approval reference. The options
are proposals for review and carry no default approval.

| Decision | Options or evidence to review |
|---|---|
| RPO | Choose the maximum tolerable data loss. Compare periodic logical backups with continuous WAL archiving and account for paired file and key recovery. |
| RTO | Choose the maximum acceptable recovery time. Measure a full isolated restore and compare it with the proposed objective. |
| Backup interval and maximum age | Choose an interval and alert threshold consistent with the approved RPO and measured backup duration. |
| Recovery identity | Name the separately authorized recovery operator and protected key access mechanism. Keep application and backup identities separate. |
| Monitoring and escalation | Name the monitoring owner, approved receiver and escalation contact. Verify actual delivery and acknowledgement. |
| Retention and legal hold | Approve daily, weekly and monthly bucket counts, protected IDs, legal-hold authority and the review process. Missing or invalid policy preserves every backup. |
| Storage and recovery location | Approve protected backup, WAL, matching application-state and isolated recovery locations. Confirm encryption, access and available capacity. |
| WAL configuration | Approve any server configuration change separately. Verify archive continuity and a recovery point on a disposable target. |

Record the decision, approving identity, reference and timestamp in protected
operational evidence. A successful disposable rehearsal does not approve these
settings for a live installation.

## Compose installations

Preserve the PostgreSQL volume, application data volume and their matching
security keys as one recovery set. The Compose database is on a private
network and has no published port. Run PG-11 from an approved maintenance
environment on that network with PostgreSQL 18 client tools, OpenSSL, the
repository tooling and protected access to the matching application volume.
Use a separately provisioned backup identity with the permissions required
for a complete dump. Do not reuse the application role or expose the
database port for backup access.

Configure a protected local JSON file as described below, using the
certificate-matching host `db` and the mounted public CA. Provide the backup
password through the approved local credential provider in the process
environment. Mount the backup recipient certificate and recovery private key
only to the appropriate maintenance identities. Preserve the secret volumes
and their recovery references separately in protected storage.

```sh
python -m scripts.database.pg11_backup --config <protected-config.json> backup --state-quiesced
python -m scripts.database.pg11_backup --config <protected-config.json> inventory
python -m scripts.database.pg11_backup --config <protected-config.json> monitor
python -m scripts.database.pg11_backup --config <protected-config.json> restore --id <backup-id> --destination <new-directory> --key <protected-private-key> --confirm-disposable
python -m scripts.database.pg11_backup --config <protected-config.json> verify-recovery --destination <new-directory>
```

Quiesce application writes and background tasks before asserting
`--state-quiesced`. Restore only into an independently identified empty
disposable database. The restore configuration must identify that cluster,
and verification must use the matching restored files and keys. For a failed
upgrade, preserve the failed environment and restore the pre-upgrade set
into a separate environment before switching traffic. Once new writes have
occurred, reconcile them before any rollback. No command here deletes
backups. Scheduling, retention and legal holds require owner approval.

`python -m scripts.database.pg11_backup --config <protected-config.json> <command>` manages backups. Use a protected local configuration file and the approved process credential provider. Passwords are read from the environment and never accepted as command arguments.

## Configuration

Provision a private, non-synchronized storage root and its WAL archive directory before use. Windows roots require a protected DACL containing only the current owner, SYSTEM, Administrators and explicitly configured `allowed_sids`. On POSIX the current user must own the root with no group or other access. Keep the recipient private key in a separately protected directory. The current OpenSSL integration requires a private key accessible to the approved recovery identity without an interactive passphrase. Use an approved protected key provider or encrypted volume as required by policy.

The configuration supplies `storage_root`, `allowed_sids`, `application_data`, `recipient_certificate`, `wal_archive_directory`, and absolute paths in `tools` for `pg_dump`, `pg_restore`, `pg_basebackup`, `pg_verifybackup` and `openssl`. `connection` contains `host`, `port`, `database`, `user` and `ca`. PostgreSQL 18 and hostname-verified TLS are required. Remove inherited libpq settings. Use a dedicated non-administrative backup identity with the required read permissions and replication privilege for physical backups. Application, migration, owner and superuser identities are rejected. `XACIONA_BACKUP_PASSWORD` supplies the backup credential. Optional `configuration_files` maps safe names to required protected configuration files included in the encrypted state archive.

For scheduling, supply `schedule.interval_seconds` and `schedule.approval_reference` from the owner. Configure `monitoring.max_backup_age_seconds`, `monitoring.min_free_bytes` and, for notifications, `monitoring.receiver_approval_reference`. Supply the approved receiver through `XACIONA_BACKUP_ALERT_URL` only when dispatch is authorized. Retention requires an approved `retention.approval_reference`, integer `daily`, `weekly` and `monthly` bucket counts, and a `legal_holds` list of backup IDs. Optional `protected_backup_ids` are preserved. Missing or invalid policies preserve every backup. No command deletes backups.

## Commands

- `backup` creates an encrypted custom-format database backup and, when configured, encrypted external state. `--state-quiesced` is an operator attestation that external state was quiesced across the database snapshot. Without it the result is not eligible for complete application restore.
- `scheduled` executes only when due. `schedule-loop --poll-seconds <n> --ticks <n>` performs bounded scheduled checks. Use the approved scheduler to invoke it. Do not assert quiescence for a running application unless the approved coordination procedure establishes it.
- `inventory`, `retention` and `monitor` verify existing evidence. `monitor --dispatch-approved` explicitly enables delivery to the approved receiver. Monitoring can include the server archive state with `monitor_archive` set to true.
- `restore --id <id> --destination <new-directory> --key <protected-private-key> --confirm-disposable` restores only to the configured, empty, explicitly identified disposable database. Set `restore_connection.system_identifier` and supply `XACIONA_BACKUP_RESTORE_PASSWORD`.
- `verify-recovery --destination <directory>` uses `verification_connection` and `XACIONA_BACKUP_VERIFY_PASSWORD` to check key markers, audit history, TOTP decryption and file references. `--runtime` additionally requires a separately configured synthetic `runtime_connection`, `runtime_probe` and approved synthetic probe credentials. It mutates the disposable target.

## WAL and recovery

`archive-command` prints the command for operator review. An authorized administrator must configure PostgreSQL WAL archiving separately. `validate-wal` checks the running settings, protected destination and archive status without modifying the server. `physical-backup` requires an explicit `physical_storage_encryption_approval` for encrypted storage and runs `pg_verifybackup` after `pg_basebackup`.

`prepare-recovery --base-id <id> --destination <new-directory> --target-name <restore-point> --port <unused-port> --certificate <cert> --key <key>` prepares an isolated clone. It does not start PostgreSQL. The operator starts the clone under the approved identity and verifies the named restore point with `verify-recovery-point --destination <directory> --lsn <lsn>`. Configure `recovery_point_connection` with loopback host, `disposable_attested`, and the expected system identifier. Retain the original backup and WAL archive. The application state must be paired with the recovery point separately.

The synthetic integration runner is `python -m scripts.database.pg11_disposable_test --pg-bin <bin> --openssl <openssl> --output artifacts/<new-report>.json --run`. It creates and stops a private PostgreSQL 18 cluster. Its protected, ignored artifacts are retained for investigation. No retention period or production schedule is implied.
