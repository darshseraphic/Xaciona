# Migrating an existing SQLite installation

SQLite is a legacy option. New installations default to PostgreSQL 18. Starting either backend does not transfer existing data.

Keep the original SQLite installation intact. Starting the default Compose
deployment creates a separate PostgreSQL installation even if the legacy
directory is present. It does not import anything. Do not attach an existing
SQLite data directory to the new service. Use the project name printed by
setup for all Compose commands.

1. Stop all writers in an owner-approved maintenance window. Capture a
   consistent SQLite backup using the SQLite backup API or the protected
   capture procedure in [PG-10 representative rehearsal](PG10-REPRESENTATIVE-DATA-REHEARSAL.md).
   Capture durable files, upload state and matching original security keys
   at the same consistency boundary. Verify integrity and SHA-256 manifests.
2. Store the snapshot, storage and key references in a protected location
   outside Git. Never upload keys or database contents to CI. Verify source
   identity and schema compatibility using the existing PG-10 intake.
3. Provision a fresh disposable PostgreSQL 18 target with verified TLS.
   Prepare the separate capture and execution authorizations described in
   [PG-10 handoff](PG10-REPRESENTATIVE-DATA-REHEARSAL.md). The handoff invokes
   PG-4 through PG-7 in dependency order. It requires original-key access
   authorization and an independently verified target.
4. Run the protected handoff using the owner-approved local references

   ```sh
   python -m scripts.database.pg10_handoff prepare --protected-root <root> --authorization <authorization.json> --capture <capture> --run <new-run>
   python -m scripts.database.pg10_handoff execute --protected-root <root> --authorization <authorization.json> --capture <capture> --run <new-run>
   ```

   These commands require the existing protected authorization, completed
   capture, migration credentials and target identity checks. They are for a
   disposable rehearsal, not production cutover. Use a new run directory
   for each attempt. Stop on any discrepancy.
5. Review row and key reconciliation, foreign keys, sequences, binary hashes,
   audit-chain and key continuity, runtime probes and the separate recovery
   result. Preserve the five historical PG-6 unavailable-payload exclusions
   by their exact manifest identities. Additional missing files require
   investigation and approval.
6. Plan a separately authorized final cutover only after acceptance. Keep
   SQLite and its matching storage and keys available. Before PostgreSQL
   accepts new writes, rollback can restore the unchanged SQLite deployment.
   After new PostgreSQL writes, a configuration switch alone loses data.
   Quiesce writes and obtain an approved reconciliation/recovery plan first.

The default Compose initializer is for fresh installations. It cannot import
an existing SQLite database. Production cutover and transfer of a rehearsed
database into a deployed environment remain explicit operator operations.

The [retirement inventory](SQLITE-RETIREMENT-INVENTORY.md) identifies remaining compatibility and migration dependencies. SQLite retirement is blocked until production cutover, recovery and installation eligibility are independently accepted.
