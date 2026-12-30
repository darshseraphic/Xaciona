# PG-10 application recovery

## WP-6 result

Representative recovery was **not executed**. No authorized database dump, paired storage, key references or separate recovery environment were provided. The WP-5 synthetic restore is historical evidence only.

## Recovery set

Capture a consistent PostgreSQL custom-format backup and the corresponding file payload and partial-upload storage. Include approved references to the audit, rate-limit and TOTP keys, key integrity/ready markers, application configuration and version, and relevant recovery metadata. Record the consistency boundary, backup checksum, storage manifests and pairing reference together. Key custody and recovery access follow the approved secret-management policy. Never place private keys, plaintext secrets or user data in Git or ordinary artifacts. Obtain owner-approved retention, RPO and RTO separately.

## Inventory and restoration

The `recovery-inventory` command checks the checksum and custom-format header of an authorized protected dump and checks protected storage against owner-provided digests. It only checks that opaque key, configuration and pairing references exist. It never opens keys, restores a database or proves key pairing.

The [canonical WP-7 procedure](PG10-REPRESENTATIVE-DATA-REHEARSAL.md) governs the
handoff. The underlying `recovery-inventory` operation requires separate
`recovery_inventory` permission and accepts inputs only inside the approved
`recovery_directory`.

The storage digest is SHA-256 over sorted relative POSIX paths, file lengths and per-file SHA-256 values, encoded as compact ASCII JSON arrays followed by a newline. Use the same protected manifest generation convention for the approved backup set. Empty directories contribute no entries. The output reports counts and verification status only. An `inventory_only` result is not recovery acceptance.

In a separately authorized disposable recovery environment, verify the target identity and TLS before restoring into a new database. Restore the paired storage and approved key references through the secret manager. Run PG-7 audit-chain and key-marker verification, decrypt TOTP material internally with the approved key, and verify file hashes and relationships against the paired manifest. Start an isolated application with synthetic probe accounts, test authentication and messaging, and confirm shutdown and pool reconnection. Record sanitized outcomes and any exceptions. Never restore over an existing operational database or delete historical backups.
