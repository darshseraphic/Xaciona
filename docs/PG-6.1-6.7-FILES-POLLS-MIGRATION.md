# XACIONA PG-6.1–PG-6.7 — Files, Uploads, Approvals and Polls

## Status and scope

PG-6 tooling is implemented in this repository. The Python unit/security tests have been run in an isolated development environment; the Windows staging database, live SQLite database, and real source/destination blob directories have not been accessible from that environment. Therefore PG-6 is **implemented, but not host-accepted** until the Windows operator completes the dry-run, Apply, and independent VerifyOnly gates described below.

PG-6 migrates the following SQLite tables into the already provisioned PostgreSQL `xaciona` schema:

- `files`
- `uploads`
- `file_upload_approval_requests`
- `polls`
- `poll_options`
- `poll_votes`

PG-5 owns the groups, memberships, messages and message-level state. PG-5 imported the minimal `files` metadata rows referenced by `messages.file_id`. PG-6 verifies those rows against the accepted PG-5 source digest and **does not replace, delete, or regenerate their IDs**. It imports the remaining file metadata around that immutable dependency subset.

## Storage architecture decision

The inspected application currently stores bytes on the durable filesystem at:

- `DATA_DIR/files/<32-hex-file-id>` for completed attachments;
- `DATA_DIR/uploads_tmp/<32-hex-upload-id>` for active, incomplete uploads.

Upload completion moves the temporary file to the completed-files directory and creates the matching `files` row/message. The application routes directly use these directories; the repository does not currently have a pluggable object-storage adapter. PG-6 therefore preserves the existing filesystem contract and does not introduce an untested object-storage abstraction. Moving to S3-compatible/object storage should be a separate storage-adapter project after PG-6.

PostgreSQL stores metadata, ownership, approvals, poll definitions, options, votes and relationships. It does not store the file bytes in `BYTEA`. Blob data is copied as private ordinary files to a separate staging root configured as `XACIONACHAT_DATA` for the PG-6 runtime probe.

Redis is neither required nor used for durable PG-6 work.

## Phase implementation

| Phase | Implementation | Gate |
|---|---|---|
| PG-6.1 | Read-only SQLite integrity/FK/schema/semantic inventory; full PG-5 snapshot cross-check; file and active-upload blob size/SHA-256 inventory; role, schema and destination checks; capacity reservation | No SQLite, PostgreSQL row, or destination-blob writes |
| PG-6.2 | Import all file metadata except the exact PG-5 attachment dependency rows | Preserve file IDs; metadata hash must match |
| PG-6.3 | Full mode: stream file and active-upload blobs in bounded 4 MiB chunks and verify SHA-256. Metadata-only mode: explicitly waive legacy completed-file payload transfer, while still requiring active upload fragments to be present and verified | Full mode verifies every payload; metadata-only mode reports the exact exclusion and leaves attachment metadata intact |
| PG-6.4 | Import active upload rows and complete approval-request lifecycle state | Preserve owner, group, status, reviewer, timestamps, decision and upload association |
| PG-6.5 | Import polls, options and votes in dependency order | Preserve IDs, message relationships, flags, positions, and vote identities |
| PG-6.6 | Reconcile each table and blob manifest; check relationships, sequence safety, versioned index migration and least-privilege grants | All metadata hashes, blob hashes, references, sequences and grants pass |
| PG-6.7 | Run the real FastAPI application against PostgreSQL and target filesystem storage | Multi-chunk upload/complete/download, member-only file authorization, restricted-upload gate, single/multi-choice polls, results, anonymous-vote privacy and cleanup pass |

## Security and safety controls

### Source protection

- SQLite is opened through a `mode=ro` URI, `PRAGMA query_only=ON`, `PRAGMA trusted_schema=OFF`, and a held read snapshot.
- `PRAGMA integrity_check` and `PRAGMA foreign_key_check` must pass.
- Source users and PG-5-owned tables must still match the previously accepted PG-5 data verification report. This protects PG-5 message/file links from being migrated against a later, incompatible SQLite state.
- The source file and storage roots are checked for symlinks/reparse points. Blob identifiers must be 32-character hexadecimal opaque keys before they are used in a filesystem path.
- Source files and active upload fragments are only read and hashed. PG-6 never deletes or renames source objects.

### Destination protection

- Target storage must be separate from and non-overlapping with the source database and source storage directories.
- The Windows orchestrator creates the target storage root with a protected DACL allowing only the current operator account and `SYSTEM`, and applies the private DACL separately to `files` and `uploads_tmp`.
- Target directories reject unexpected names, symlinks/reparse points, directories, special files, and partial-copy artifacts. Existing expected-key objects are reused only after full size/SHA-256 validation; differing objects are never overwritten.
- Before Apply, available disk capacity is checked per destination volume. Required blob bytes plus a safety reserve of at least 1 GiB or 10% of required bytes (whichever is larger) must be available.
- Each transferred blob is streamed through a uniquely named exclusive `.pg6-part-<id>` file. Its length and SHA-256 must match before a no-overwrite hard-link promotion makes it available under the final key.
- In metadata-only mode, no completed legacy file payload is opened, hashed, or copied. The report records counts, declared bytes, and missing opaque IDs. Existing message-to-file foreign keys and all file metadata remain unchanged. The app's existing download route reports missing target payloads as HTTP 404. This is a deliberate content-loss scope decision, not a content-integrity success.
- If a process or machine stops abruptly and leaves a `.pg6-part-*` artifact, the next preflight blocks. Inspect and remove only the confirmed incomplete staging artifact before retrying; never remove source files.
- Unknown/orphan source storage objects block PG-6. The migration does not guess whether an orphan is disposable and does not copy or delete it.

### Database and role protection

- Data work uses `session_user=xaciona_migrator` and transaction-local `SET ROLE xaciona_owner`.
- Apply first completes source, target, PG-5 and capacity preflight. Blob copies are performed before opening the short metadata transaction, so large file streams do not hold a PostgreSQL transaction open.
- File metadata, uploads, approvals, polls, options, votes, sequences, runtime grants and the additive PG-6 workload-index migration are handled within the PostgreSQL data transaction. A metadata/reconciliation failure rolls back the transaction. Previously verified blobs can be reused safely on a retry if the target transaction did not commit.
- `xaciona_app` must remain a restricted non-inheriting login with no role memberships, superuser, database creation, role creation, replication, bypass-RLS, schema-create, database TEMP or managed-schema object ownership.
- `xaciona_app` must not access PG-7 security/audit tables or the migration ledger.
- PG-6 grants only `SELECT/INSERT/UPDATE/DELETE` on the six PG-6 tables and `USAGE/SELECT` on the polls/options identity sequences. It verifies that `TRUNCATE`, `REFERENCES`, `TRIGGER` and sequence `UPDATE` privileges are absent.

### Large-traffic indexes

A new forward-only PostgreSQL schema migration `0002` adds these indexes without changing the PG-3.3 baseline schema/checksum:

- `idx_files_group_id` — group-scoped file maintenance/list operations;
- `idx_files_uploader_id` — uploader-scoped account cleanup and administration;
- `idx_uploads_user_created` — user-scoped active upload queries;
- `idx_uploads_created` — stale-upload cleanup;
- `idx_poll_votes_poll_user` — efficient replacement of a participant's selection set within a poll.

Existing poll-option, poll-vote and approval workflow indexes remain in place. File bytes remain outside PostgreSQL so database storage, WAL, backups and buffer cache are not burdened with multi-gigabyte blobs. The application still owns the filesystem streaming path; end-to-end production load/performance benchmarking is part of the later cutover/performance gates and is not claimed by PG-6 unit tests.

## Windows operator workflow

Run from the repository root in the Windows account that owns the CurrentUser DPAPI credentials. The normal source directory resolution matches the PG-5 workflow (`XACIONACHAT_DATA`, then `XACIONA_DATA`, then `OFFICECHAT_DATA`, then `<repo>\data`). Set `-SourceDataDirectory` explicitly if the live SQLite/blob directory is elsewhere.

Use the accepted PG-5 reports:

```powershell
$PG5Data = Join-Path "$env:LOCALAPPDATA\XACIONA\PG5-Reports" `
    "PG5-messaging-verify-20261215-210922-609-f030e682.json"
$PG5Runtime = Join-Path "$env:LOCALAPPDATA\XACIONA\PG5-Reports" `
    "PG5-runtime-20261215-210922-609-f030e682.json"
```

### 1. PG-6.1 read-only dry-run

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

.\scripts\database\windows\PG6-Run-FilesPollsMigration.ps1 `
    -PG5DataReport $PG5Data `
    -PG5RuntimeReport $PG5Runtime
```

Review the report printed by the runner. It must have `status=ready_for_apply`, no writes, unchanged SQLite, no orphan blobs, enough destination capacity and an isolated PostgreSQL target. The dry-run does not create the destination storage directories or copy files.

### 2. PG-6.2–PG-6.6 Apply and PG-6.7 runtime acceptance

Only after reviewing the successful dry-run report:

```powershell
$PG6DryRun = "<full dry-run report path printed above>"

.\scripts\database\windows\PG6-Run-FilesPollsMigration.ps1 `
    -PG5DataReport $PG5Data `
    -PG5RuntimeReport $PG5Runtime `
    -DryRunReport $PG6DryRun `
    -Apply
```

The runner creates the private target storage root, performs the migration, applies the additive schema index migration inside the data transaction, then runs real HTTP runtime acceptance as `xaciona_app`. Save the original successful PG-6 Apply report path. Do not repeat `-Apply` after a committed data transaction.

### 3. Independent VerifyOnly and runtime acceptance

```powershell
$PG6Apply = "<original successful PG-6 Apply report path>"

.\scripts\database\windows\PG6-Run-FilesPollsMigration.ps1 `
    -PG5DataReport $PG5Data `
    -PG5RuntimeReport $PG5Runtime `
    -StateMigrationReport $PG6Apply `
    -VerifyOnly
```

VerifyOnly checks the same SQLite metadata/blob digests against the original Apply manifest, every target table, every physical target object, PostgreSQL indexes, sequences, references, and runtime privileges. It performs no migration writes. PG-6.7 uses disposable application fixtures and removes them before it reports pass.

For a non-default source or target directory, pass the same `-SourceDataDirectory` and `-TargetStorageRoot` values on all three invocations. If runtime acceptance fails after Apply, fix the reported issue and use VerifyOnly with the original Apply report; never rerun Apply.

## Reports

Reports are saved locally under `%LOCALAPPDATA%\XACIONA\PG6-Reports`. The data report contains aggregate counts, sizes, hashes, phase statuses and sanitized diagnostics. It does not contain blob bytes, message content, passwords, tokens or approval notes. The runtime report records which HTTP checks passed and whether all temporary database/filesystem fixtures were removed.

The HTTP acceptance exercises a multi-request upload larger than one configured chunk, attachment download by a conversation member, denial to a non-member, a single-choice poll rejecting multiple selections, multi-choice voting, results, and anonymous voter privacy. It also confirms a restricted-file approval request is created before upload and that uploading without an approved request is rejected before any bytes are accepted. The full administrator approve/reject decision flow requires a session-bound step-up grant in `security_verification_grants`; that table belongs to the later PG-7 security-state boundary, so PG-6 does not grant the app role access to it. PG-7 acceptance should complete that end-to-end step-up decision test.

The report invariants remain:

- `sqlite_source_modified=false`
- `cutover_authorized=false`
- `production_cutover_authorized=false`
- Redis not used for durable migration

## Development-environment validation performed

- `python -m compileall -q` for the new PG-6 modules, CLIs and PostgreSQL migration module: passed.
- PG-6 synthetic read-only, storage inventory, symlink/path validation, streaming copy, corruption/no-overwrite, destination inventory, capacity and semantic tests: passed.
- PostgreSQL migration registry tests for version `0002`: passed.
- Combined targeted migration/security test command: **34 passed**.
- Existing upload, poll, media-library and file-approval application regression tests: **21 passed**.
- Full repository test suite was also attempted, but did not complete within the available execution window (it reached approximately 63% before timeout). No failure was reported before timeout; this is not a full-suite pass.

These are offline/isolated tests. They do not certify the user's live Windows PostgreSQL database, actual SQLite data/storage inventory, physical volume capacity, Windows ACLs, or real application runtime against the staging database. Those require the host workflow above. Production remains on SQLite and no cutover is authorized.


## Explicit metadata-only execution

Use this only when the operator has decided that historical attachment bytes are not required. It preserves the `files` rows and all `messages.file_id` foreign keys, migrates uploads/approvals/polls, and tests new file upload/download functionality. It does **not** restore legacy attachment content. Do not describe PG-6.3 as completed in this mode: its payload transfer is `waived_by_operator`, and the resulting overall status is `passed_with_scope_exclusions`. A separate future content import can be designed if those legacy attachments are needed.
