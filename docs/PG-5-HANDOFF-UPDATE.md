# Codex handoff update — PG-5.1

Append or merge this section into the current live `codex.md` after reviewing `git diff`:

## PG-5 status

- PG-4.1 through PG-4.6 have been accepted by the user against `xaciona_pg42_test` (latest accepted PG-4 account-state verification plus PG-4.6 runtime report).
- PG-5 architecture is documented in `PG-5-MESSAGING-GROUPS-CONVERSATION-MIGRATION-ARCHITECTURE.md`.
- PG-5.1 read-only inventory/preflight implementation has been added in `tools/database_migration/pg5_preflight.py` and exposed through `scripts/database/windows/PG5-Run-MessagingMigration.ps1`.
- PG-5.1 implementation is not yet accepted on the Windows host. The next task is to run its read-only preflight and review the sanitized report.
- PG-5.2–PG-5.6 import, reconciliation, and runtime acceptance have not yet been implemented. Do not run an apply operation or claim PG-5 complete.
- The SQLite source remains read-only/production authoritative. `xaciona_pg42_test` remains a staging target. Production cutover remains unauthorized until PG-10.
- PG-5 ownership is the 11-table scope in the architecture document; only referenced `files` metadata rows are a PG-5 FK dependency. Full files/uploads/blobs and polls remain PG-6.
