# PG-10 data reconciliation

The later run in `artifacts/pg10-wp4-live-29/` also restored the synthetic database from a custom-format dump and matched all 33 tables. Files and keys were not restored in that exercise.

The PG-10 comparator reads one SQLite snapshot and a repeatable-read, read-only PostgreSQL transaction. It compares every mapped column of 33 entities, including identifiers, relationships, binary columns and cryptographic ciphertext. It uses typed, order-independent multiset digests internally and emits only counts and equality results. It does not expose passwords, tokens, ciphertext, key material or row digests.

PG-4 sessions and challenges are filtered using the exact `snapshot_cutoff_epoch` from the account-state apply report. PG-7 server settings are scoped to the rate-limit markers and cleanup timestamp, with `storage_limit_gb` handled by PG-10. Unknown tables and other setting keys block reconciliation. A mismatch is classified as a value mismatch or key-coverage mismatch, with duplicate counts on the affected keys. These classifications require investigation and owner review.

The SQLite migration ledger is independent of the PostgreSQL ledger. The target gate compares the latter to the immutable PostgreSQL migration registry. Source and destination schema catalogs record keys, indexes, constraints and SQLite-specific constructs. Compare definitions during review. Full foreign-key definition parity and sequence safety still require the phase-specific verification reports.

File metadata equality does not prove payload equality. Require PG-6 streaming hash and reference verification, including the exact five historical waived identities when present. Never fabricate missing payloads. Ciphertext equality does not prove decryption or audit integrity. Require PG-7 original-key marker checks, TOTP decryption and audit-chain verification.

The synthetic live run in `artifacts/pg10-wp4-live-29` passed all 33 table comparisons, including one file, one poll, two options, one vote, three users, one group and three messages. Security history was empty. Reports contain the exact counts and catalog evidence. This result does not establish production equivalence.
