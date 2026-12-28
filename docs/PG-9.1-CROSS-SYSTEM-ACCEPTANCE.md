# PG-9.1 — Cross-System Evidence and Data Integrity

**Phase:** PG-9.1  
**Mode:** Read-only  
**Target:** Local PostgreSQL staging database matching `xaciona_pg*_test`  
**Result:** **Accepted** (historical point-in-time evidence)  
**Production cutover:** Not authorized

## Latest accepted evidence

The user-confirmed accepted report is:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG91-cross-system-20261225-193939-661-c8d93baf8f.json`

It recorded `status=passed` and staging migration-ledger current version `0005`, after the scoped administrator-operation remediation. This is an immutable historical report, not a live view of the staging ledger today.

A later read-only diagnostic confirmed that the live staging database `xaciona_pg42_test` had advanced to migration `0006` (versions `0001`–`0006`, registry-matching checksums). Migration `0007` was pending on staging at the time of PG-9.2 preparation. Do not edit the historical PG-9.1 report to make it appear to show `0006`; validate the current staging ledger independently when a new phase requires it.

## Purpose

PG-9.1 verifies the accepted PG-4 through PG-8 evidence chain, inspects the current SQLite production source and isolated PostgreSQL staging target, validates the PostgreSQL migration ledger against the immutable migration registry, and records structural/data-integrity observations.

This is an evidence and verification stage. It does not perform any data reconciliation or migration.

## Checks

- Accepted PG-4.1 preflight, PG-4.2 verify-only, PG-4.3–PG-4.6 verify-only, PG-4.6 runtime, PG-5 data/runtime, PG-6 data/runtime, PG-7 final and PG-8 final reports are located, parsed and hashed. PG-4.2 account/bootstrap reconciliation and PG-4.6 probe cleanup are checked explicitly.
- The PG-6 metadata-only historical payload exclusion remains explicit. Metadata and message relationships remain in scope; the five unavailable historical file payloads are not represented as transferred.
- SQLite is opened through a read-only URI with `PRAGMA query_only=ON`; `integrity_check`, `foreign_key_check`, required table/column presence and aggregate table counts are recorded.
- PostgreSQL connects to loopback only as `xaciona_migrator`, switches transaction-locally to `xaciona_owner`, and confirms `transaction_read_only=on` before inspecting the `xaciona` schema.
- The original PG-9.1 acceptance compared applied PostgreSQL migration versions, names and SHA-256 checksums with the immutable migration registry through `0005`, after migration `0005` was applied. The later staging ledger advance to `0006` is recorded above and does not change the content of this accepted report.
- Required tables, columns and indexes are checked. Unvalidated foreign-key constraints are reported.
- Aggregate table counts and order-independent digests over selected non-secret identity/relationship columns are compared. PostgreSQL fingerprint scans use server-side cursors to bound client memory. Current SQLite/target differences are informational because SQLite remains live production and PostgreSQL is a staging snapshot; such differences are not, by themselves, proof of migration loss.
- The effective privileges of `xaciona_app` for user-account administration are inspected without attempting a write.

## Administrator permission remediation

The original PG-9.1 report identified the PG-7 migration `0004` runtime gap: `xaciona_app` can read users and perform a small set of authentication-lifecycle column updates, but administrator account-management routes also require create, delete, display-name, role and password-reset operations.

The remediation is forward-only migration `0005` (`pg91_scoped_administrator_account_operations`). It installs narrowly scoped `SECURITY DEFINER` functions owned by `xaciona_owner`, with fixed `search_path` and `row_security=off`. The application role receives only `EXECUTE` on these functions, not direct `users` table `INSERT`, `DELETE`, identity-sequence `USAGE`, or privileged-column `UPDATE` grants. An internal actor validator is not executable by `xaciona_app`; public-facing functions require a live, active, TOTP-enrolled administrator actor. Application routes retain their existing session, password/TOTP step-up and audit checks.

Migration `0006` subsequently added/extended the scoped administrator deletion operation to remove the matching `join_requests` record and the target user within the privileged database function. The current PG-9.2 runtime failure shows that the administrator deletion route still reaches a direct `DELETE FROM join_requests` in at least one path; this is a PG-9.2 application-integration blocker, not a reason to widen table privileges.

Do not resolve permission findings by granting unrestricted `INSERT`/`UPDATE`/`DELETE` on the whole users table or broad `DELETE` on other tables. Existing applied migrations remain immutable. See `docs/PG-9.1-REMEDIATION-ADMINISTRATOR-OPERATIONS.md` for the original `0005` design and historical apply record.

## Acceptance boundary

The PG-9.1 cross-system acceptance runner is read-only. The accepted report confirms the historical point-in-time cross-system checks; it does not prove PG-9.2 application runtime acceptance, PG-9.3 restore acceptance or production readiness. PG-9.2 currently remains blocked by two runtime deletion-path permission failures.

SQLite remains production. PostgreSQL remains isolated staging. Production cutover is not authorized.
