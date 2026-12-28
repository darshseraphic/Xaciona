# XACIONA

[![GitHub Actions CI](https://github.com/darshseraphic/Xaciona/actions/workflows/ci.yml/badge.svg)](https://github.com/darshseraphic/Xaciona/actions/workflows/ci.yml)

**Self-hosted messaging and collaboration, with account management, groups, direct conversations, file sharing, polls, administrator controls, and layered security.**

XACIONA is a Python/FastAPI application intended to be operated by the server owner. It combines a browser-based collaboration interface with a backend that manages identity, sessions, conversations, messages, uploads, polls, server administration, and security records.

> [!IMPORTANT]
> **Database migration status (28 December 2026):** PG-3 through PG-8 have passed their reported staging acceptance. PG-6 retains an explicit exclusion for five unavailable historical file payloads; their metadata and message relationships were preserved. PG-8 passed final staging acceptance (PG-8.1 through PG-8.7), with 455 database/SQLite/PG-7 regression tests passing; the separately controlled PostgreSQL restart/recovery drill and HTTP/WebSocket end-to-end load test remain outstanding. **PG-9 is in progress:** PG-9.1 and PG-9.2 are accepted. PG-9.2 passed disposable PostgreSQL application runtime acceptance on 28 December 2026: migrations 0001–0008 were verified in the generated clone, all 22 runtime tests passed, there were zero known runtime gaps, and the disposable database and temporary files were removed. The run verified both administrator account deletion and member self-deletion under `xaciona_app`. The source staging database and production SQLite were not modified. PG-9.3 recovery acceptance remains pending; PG-9.4 through PG-9.6 are still outstanding. **SQLite remains the production application database. PostgreSQL is the isolated migration/validation target, and production cutover is not authorized. PG-10 production cutover remains a separate, unauthorized gate.**

---

## Contents

Use this index to jump directly to a topic.

1. [Project overview](#1-project-overview)
2. [Why XACIONA is built](#2-why-xaciona-is-built)
3. [What the application provides](#3-what-the-application-provides)
4. [How XACIONA works](#4-how-xaciona-works)
   - [Startup and application lifecycle](#41-startup-and-application-lifecycle)
   - [HTTP request lifecycle](#42-http-request-lifecycle)
   - [WebSocket and live messaging](#43-websocket-and-live-messaging)
   - [Uploads and file storage](#44-uploads-and-file-storage)
   - [Background maintenance](#45-background-maintenance)
5. [System architecture](#5-system-architecture)
6. [Database architecture and data ownership](#6-database-architecture-and-data-ownership)
7. [PostgreSQL modernization roadmap](#7-postgresql-modernization-roadmap)
8. [Current migration state and accepted scope exclusions](#8-current-migration-state-and-accepted-scope-exclusions)
9. [Security model](#9-security-model)
10. [Runtime data, files, and secrets](#10-runtime-data-files-and-secrets)
11. [Install and run XACIONA](#11-install-and-run-xaciona)
    - [Windows quick start](#111-windows-quick-start)
    - [Windows launcher options](#112-windows-launcher-options)
    - [Manual and other-platform startup](#113-manual-and-other-platform-startup)
    - [Docker Compose deployment](#114-docker-compose-deployment)
12. [Configuration reference](#12-configuration-reference)
13. [Roles and common workflows](#13-roles-and-common-workflows)
14. [Development setup and tests](#14-development-setup-and-tests)
15. [Repository layout](#15-repository-layout)
16. [Backup, restore, and recovery](#16-backup-restore-and-recovery)
17. [Operations and troubleshooting](#17-operations-and-troubleshooting)
18. [Known limitations and design boundaries](#18-known-limitations-and-design-boundaries)
19. [Contributing](#19-contributing)
20. [Security reporting](#20-security-reporting)
21. [License](#21-license)

---

## 1. Project overview

XACIONA is a self-hosted collaboration server. Its backend is Python and FastAPI; its browser client is served from the application’s static assets. The application supports ordinary HTTP APIs and WebSocket connections.

The application is organized around a few connected domains:

- **Identity and access:** user accounts, password authentication, sessions, account lifecycle, TOTP, recovery codes, and step-up verification for sensitive actions.
- **Communication:** direct messages, group chats, announcement channels, membership roles, messages, message reactions, message state, and real-time delivery.
- **Files:** upload sessions, chunked upload, file metadata, message attachments, file access checks, and restricted-file approval workflows.
- **Polls:** poll definitions, options, votes, and voter/result visibility rules.
- **Administration:** join requests, account and group management, server settings, storage monitoring, security monitoring, and audit review.
- **Operations:** local data storage, database initialization and migrations, maintenance tasks, health checks, and controlled startup/shutdown.

XACIONA is designed to be deployed and administered by its operator. The operator remains responsible for securing the host, network, TLS termination, storage, backups, credentials, and access to the server.

## 2. Why XACIONA is built

XACIONA brings messaging and collaboration features into a server that the operator can install and manage. Instead of treating messaging, group membership, file sharing, account security, and server administration as unrelated services, it provides them through one application and one set of authorization rules.

The project emphasizes the following engineering goals:

1. **Operator-controlled deployment.** The application is self-hosted and keeps its durable application state in storage controlled by the operator.
2. **Consistent identity and authorization.** The same account and membership model is used by HTTP routes, WebSocket handling, message access, file access, polls, and administration.
3. **Durable state.** Accounts, sessions, conversations, messages, files metadata, polls, rate-limit state, and audit history are persisted in the configured database rather than relying on a cache for correctness.
4. **Layered security.** Authentication, TOTP, recovery codes, step-up verification, host/origin checks, CSRF validation, rate limiting, file policy, and audit logging protect different parts of the application.
5. **Controlled database evolution.** Database changes are versioned and migration work is separated from production cutover. Migration reports, reconciliation, and runtime acceptance are required before a backend transition.
6. **Maintainable application boundaries.** Routes use shared application services and a database facade, while backend-specific behavior is isolated under `app/database/` where practical.

These are design goals and implementation boundaries, not a claim that the application is end-to-end encrypted or that deploying it removes the operator’s security responsibilities.

## 3. What the application provides

| Area | Capabilities |
|---|---|
| Accounts | Registration/join requests, administrator-created accounts, profiles, account status, password changes, sessions, and account lifecycle operations. |
| Authentication | Password verification, session cookies, TOTP challenges for global administrators, recovery codes, and short-lived step-up grants for sensitive actions. |
| Conversations | Direct messages, chat groups, announcement channels, group membership, per-member roles, and conversation-specific user state. |
| Messaging | Message history and pagination, replies, forwards, reactions, stars, reports, per-user deletion/hidden state, expiry behavior, and WebSocket delivery. |
| Files | Chunked uploads, attachment metadata, file access checks, message attachments, restricted-file approval requests, and downloads. |
| Polls | Poll creation and display, options, voting, multiple-choice behavior, and voter/result visibility controls. |
| Administration | Join-request review, user and group management, server settings, storage information, live server monitoring, and security dashboards. |
| Security operations | Persistent rate limiting, security telemetry, central security audit history, integrity checks, and administrator audit tools. |

For administrator instructions and current UI workflows, see [`GUIDE.md`](GUIDE.md). For the implementation’s security controls and limitations, see [`SECURITY.md`](SECURITY.md) and [`docs/security/`](docs/security/).

## 4. How XACIONA works

This section describes the principal runtime path from launching the server to handling requests and maintaining stored state.

### 4.1 Startup and application lifecycle

The normal Windows entry point is `start.bat`. It invokes the Windows bootstrap workflow, prepares the local Python environment and required dependencies, and performs the configured PostgreSQL preparation checks. PostgreSQL preparation is infrastructure preparation; it does **not** by itself import application data or authorize PostgreSQL production traffic.

The application process is launched by `run.py`, which configures the listening address, HTTPS options, allowed hosts, and Uvicorn startup. FastAPI application composition is in `app/main.py`; startup and shutdown behavior is in `app/lifecycle.py`.

During the FastAPI lifespan, XACIONA:

1. Resolves the selected database backend and initializes its schema/migrations.
2. Runs a database health check and refuses startup if the selected database is unhealthy.
3. Initializes and verifies the audit key and audit-chain state.
4. Initializes and verifies the persistent rate-limit key.
5. Attempts to initialize optional Redis ephemeral services when explicitly enabled.
6. Creates bounded semaphores used for upload chunks and signup request bodies.
7. Starts periodic maintenance unless `XACIONA_DISABLE_BACKGROUND_MAINTENANCE` disables it.

On shutdown, XACIONA cancels maintenance, closes active WebSocket connections, clears runtime semaphores, closes Redis resources, and closes the selected database backend/pool.

The database backend defaults to SQLite. The application does not silently fall back from a selected PostgreSQL backend to SQLite when PostgreSQL fails; startup should fail visibly instead.

### 4.2 HTTP request lifecycle

A typical authenticated HTTP request follows this broad sequence:

1. The host-validation middleware checks the request host against the configured allowlist.
2. Security middleware validates request-origin and CSRF requirements for state-changing requests.
3. Authentication code resolves the session token to a user and current session context.
4. Route dependencies enforce user status, administrator requirements, group membership, or other domain authorization.
5. The route calls the relevant shared service and database operations.
6. Sensitive operations may require a fresh, short-lived step-up verification grant bound to the user, session, and action/target.
7. Relevant security-sensitive outcomes are written to the security/audit facilities.

The authentication cookie is HttpOnly. Authenticated state-changing requests use a session-bound CSRF value. Host and origin protections also apply to WebSocket handshakes. See [`docs/security/security-layer-5.md`](docs/security/security-layer-5.md) for the detailed request-security behavior.

### 4.3 WebSocket and live messaging

The WebSocket router authenticates the connection using the application’s session model and applies host, origin, and CSRF protections to the handshake. The connection hub in `app/hub.py` tracks live connections and delivers events to connected participants.

WebSocket presence and message delivery are runtime coordination features. Durable messages, membership, permissions, and conversation state belong in the database. Redis is not the authoritative store for messages or conversation history.

The application periodically revalidates WebSocket session state. On shutdown, the hub closes active connections before database resources are released.

### 4.4 Uploads and file storage

The upload route uses chunked transfer rather than requiring an entire large file to be buffered in application memory. The current application configuration defines:

- 8 MiB upload chunks.
- A 16 GiB per-file configured upper limit.
- Up to 3 active uploads per user.
- Up to 20 active uploads server-wide.
- Up to 8 concurrent chunk requests.
- A 24-hour stale-upload cleanup age.

The application uses a metadata-plus-filesystem model:

- The database stores file metadata, ownership, group/message relationships, upload state, and approval state.
- The configured data directory contains the physical file objects under `files/` and temporary upload objects under `uploads_tmp/`.

File access is authorized by the application; a storage path is not intended to be a public URL. The file policy in `app/file_policy.py` decides which file types may follow the ordinary attachment path and which require a restricted-file approval workflow. See `GUIDE.md` for the operator approval flow.

A completed upload is not equivalent to approval for every restricted file type. Approval requirements and download authorization remain application-level controls.

### 4.5 Background maintenance

The lifecycle maintenance loop periodically invokes cleanup for:

- Expired messages.
- Stale/incomplete uploads.
- Expired sessions.
- Old rate-limit buckets and security telemetry according to their retention rules.
- Expired step-up grants and old recovery-code records.
- Audit retention/archival through signed checkpoints when integrity verification allows it.

Audit archival errors are logged and cause the relevant archive operation to be skipped rather than deleting records when integrity cannot be confirmed.

## 5. System architecture

```text
                         USERS / BROWSERS
                                |
                     HTTPS HTTP APIs + WebSocket
                                |
                                v
                     +---------------------+
                     |   XACIONA / FastAPI |
                     |                     |
                     | Host / Origin / CSRF|
                     | Session / TOTP      |
                     | Authorization       |
                     | Domain routes       |
                     +----------+----------+
                                |
                +---------------+----------------+
                |               |                |
                v               v                v
        +---------------+ +-------------+ +------------------+
        | PostgreSQL or | | File system | | Redis (optional) |
        | SQLite        | |              | | ephemeral only   |
        | durable state | | file bytes   | | cache/guards     |
        +---------------+ +-------------+ +------------------+
                |
                v
     Accounts, sessions, groups, messages,
     files metadata, uploads, approvals,
     polls, votes, rate limits, audit state

     Cryptographic key files remain outside the database
     in the protected XACIONA data directory.
```

The diagram shows the logical target architecture. In the current migration period, SQLite is the production source and PostgreSQL is the isolated staging target. The two database engines must not be treated as active dual-writers.

## 6. Database architecture and data ownership

### 6.1 Database access boundary

Application database access is centralized through the `app.db` facade and the backend package under `app/database/`.

The database package contains:

- Backend configuration and backend selection.
- Shared connection, cursor, row, transaction, and error contracts.
- SQLite and PostgreSQL adapters.
- PostgreSQL schema creation/validation and versioned migrations.
- PostgreSQL SQL compatibility helpers.
- Runtime health and integration checks.

The project does not use an ORM as its primary database abstraction. Runtime SQL is issued through the shared database connection interface and must be reviewed for backend-specific transaction, placeholder, row, and conflict-handling semantics.

### 6.2 Current production and staging roles

| System | Current role | Authority |
|---|---|---|
| SQLite `officechat.db` | Existing production/source database | Production source of truth until the approved cutover. |
| PostgreSQL staging database `xaciona_pg42_test` | Migration and runtime acceptance target used in the current work | Staging copy; not production authority yet. |
| Redis | Optional ephemeral authentication helper/cache | Never authoritative for durable application records. |
| Filesystem | Physical upload and attachment bytes | Stores bytes; database stores metadata and authorization relationships. |

Do not point production traffic to the staging database merely because migration phases have passed. PG-10 is the separate production cutover gate.

### 6.3 PostgreSQL role separation

The migration environment uses separated database identities:

- `xaciona_owner`: non-login role owning application schema objects.
- `xaciona_migrator`: login role used by migration operations and permitted to assume the owner role only through the configured `SET ROLE` path.
- `xaciona_app`: restricted runtime login role used by the application.

The runtime role must not be a superuser, own schema objects, create roles/databases, bypass row-level security, or access migration-ledger/security objects outside its explicit application contract. Avoid `GRANT ALL` and avoid using the migration identity as the application connection.

### 6.4 Redis boundary

Redis is optional and explicitly enabled with `XACIONA_REDIS_ENABLED` and `XACIONA_REDIS_URL`. It is used as a best-effort secondary store for disposable authentication counters and challenge metadata. PostgreSQL/database-backed controls remain active when Redis is unavailable. Non-loopback Redis connections require TLS and a dedicated ACL user.

Redis does not own durable users, sessions, TOTP secrets, messages, files metadata, uploads, approvals, polls, votes, rate-limit durable state, or audit history.

## 7. PostgreSQL modernization roadmap

The PG labels are project migration milestones, not application security-layer numbers.

| Phase | Scope | Current status |
|---|---|---|
| PG-3 | PostgreSQL backend, schema, SQL compatibility, migrations, pooling, role separation, and runtime integration | **Complete and accepted.** |
| PG-4 | Users, authentication records, join requests, user settings, sessions, and account state | **Complete and accepted.** |
| PG-5 | Groups, memberships, conversations, messages, reactions, and message-level user state | **Complete and accepted.** |
| PG-6 | File metadata, uploads, approvals, polls, options, and votes | **Complete with an explicit legacy-blob scope exclusion.** |
| PG-7 | Security state, rate limits, recovery state, cryptographic continuity, and audit history | **Complete and accepted in staging.** |
| PG-8 | PostgreSQL connection-pool configuration, connection lifecycle, health/recovery, observability, query/index profiling, and load testing | **Complete and accepted in staging (PG-8.1 through PG-8.7 and consolidated final acceptance).** |
| PG-9 | SQLite-to-PostgreSQL migration utility and operational readiness (PG-9.1 through PG-9.6) | **In progress. PG-9.1 and PG-9.2 accepted; PG-9.3 recovery/restore host acceptance pending; PG-9.4 through PG-9.6 remain.** |
| PG-10 | Full regression testing and controlled production cutover | **Not started; not authorized.** |
| PG-11 | PostgreSQL backup and recovery management | **Not started as a separate phase.** PG-9.3 includes prerequisite restore/recovery acceptance. |
| PG-12 | SQLite legacy-mode retirement (optional) | **Deferred / optional.** |

### PG-3 — PostgreSQL infrastructure

Introduced and accepted the PostgreSQL backend, schema/migration infrastructure, SQL compatibility, connection pooling, startup integration, runtime checks, and role separation. Provisioning PostgreSQL is distinct from importing production records or switching application traffic.

### PG-4 — Authentication and account state

Migrated users and account-related state, including the accepted user import and subsequent account-state migration. User identity and relationships were reconciled in the staging PostgreSQL target. The original SQLite source remained unchanged.

### PG-5 — Groups and messaging

Migrated groups, members, conversation user state, membership events, blocked-user state, messages, reactions, stars, reports, and per-user message deletion/hidden state. Message references, canonical direct-message identity, source/target hashes, foreign keys, sequences, and application HTTP/WebSocket behavior were verified.

### PG-6 — Files, uploads, approvals, and polls

Migrated file metadata, upload/approval table state, polls, poll options, and votes. The PG-6 runtime acceptance verified chunked upload, upload completion, download integrity, missing legacy attachment behavior, authorization denial, PostgreSQL role identity, and cleanup.

**Explicit PG-6 exclusion:** five historical file payloads were absent from the source filesystem. Their metadata and existing PG-5 message references were preserved, but their physical contents were not transferred. PG-6.3 was recorded as `waived_by_operator`; the successful status is `passed_with_scope_exclusions`, not a claim that those historical blobs were migrated. A request for one of those unavailable legacy payloads returns HTTP 404. New upload/download behavior passed the staging runtime tests.

### PG-7 — Security and audit (complete and accepted)

PG-7 security and audit migration passed its reported staging acceptance. The accepted work included key continuity and provisioning, rate-limit reconciliation, TOTP recovery-state migration, original security audit history/checkpoints/chain-state import and verification, least-privilege runtime grants, schema migrations 0003 and 0004, a signed startup-release check, real application runtime, concurrency, and backup/restore and cleanup validation. The imported audit history and cryptographic continuity were verified without regenerating the historical chain. The PG-7 acceptance result is a staging result and does not authorize production cutover.

### PG-8 — Connection pooling and database optimization (complete and accepted)

PG-8.1 through PG-8.7 and the consolidated PG-8 Final acceptance passed against the isolated local PostgreSQL staging target. The work optimized the existing Psycopg 3/`psycopg_pool` architecture rather than replacing it:

- **PG-8.1 — Performance baseline:** recorded a read-only staging performance and pool baseline.
- **PG-8.2 — Pool configuration:** added validated, configurable pool waiting, connection, reconnect, and shutdown settings while preserving the existing baseline defaults.
- **PG-8.3 — Connection lifecycle:** strengthened checkout/release and transaction cleanup behavior, including commit/rollback failure handling and graceful shutdown coverage.
- **PG-8.4 — Health and recovery:** added connection health/recycling controls and recovery diagnostics. The separately controlled PostgreSQL service restart/recovery drill remains unperformed.
- **PG-8.5 — Observability:** added sanitized, process-local pool, query, transaction, health, and recovery diagnostics without exposing credentials, SQL parameters, tokens, or row data.
- **PG-8.6 — Query and index profiling:** captured read-only query plans, timing, relation/index statistics, and representative query profiles. No index changes or schema migrations were applied automatically.
- **PG-8.7 — Load testing:** exercised read-only database-layer workloads at concurrency levels 1, 4, 8, and 16, including bounded pool-saturation behavior. This was not HTTP/WebSocket end-to-end load testing.

The consolidated PG-8 Final report verified the PG-8.1 through PG-8.7 evidence and reported **455 passing database, SQLite, migration, and PG-7 startup-guard regression tests**. PG-8 acceptance is scoped to staging validation; it does not establish production readiness or authorize cutover.

### PG-9 — Cross-system migration and operational readiness (in progress)

- **PG-9.1 — Cross-system evidence:** accepted. The historical report `PG91-cross-system-20261225-193939-661-c8d93baf8f.json` records `passed` with migration ledger current version `0005`. The live staging database `xaciona_pg42_test` was subsequently inspected read-only at migration `0006`; the old report remains a valid historical snapshot and must not be edited.
- **PG-9.2 — Application runtime:** **accepted on a disposable PostgreSQL clone**. The 28 December 2026 run applied migrations `0007` and `0008` to the generated clone, verified the complete ledger `0001`–`0008`, and ran the application as `xaciona_app`: **22 passed, 0 failed, 0 errors, 0 skipped**. `known_runtime_gaps` was empty, and both the disposable database and temporary files were removed. The run verified administrator account deletion (including registration-request cleanup), member self-deletion and dependent-row cleanup, the scoped password/TOTP paths, and least-privilege restrictions. Staging PostgreSQL and production SQLite were not modified.
- **PG-9.3 — Backup/restore and restart recovery:** tooling exists; Windows/host execution remains pending. Review the recovery runner's historical PG-9.1 report precondition against the current staging ledger independently; do not edit the historical report to make a check pass.
- **PG-9.4 through PG-9.6:** operational readiness, HTTP/WebSocket load/soak testing, and consolidated PG-9 closure remain planned.

PG-9.2 uses the existing scoped administrator deletion function from migration `0006`, member security/tombstone functions from `0007`, and the scoped member cleanup function from forward-only migration `0008`. The member cleanup wrapper is `xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT)`; it composes the `0007` tombstone with dependent-row cleanup inside the privileged transaction. The PostgreSQL application route calls the scoped function, while the SQLite branch retains its SQLite-compatible behavior. No broad table DELETE privileges were granted to `xaciona_app`; migrations `0001`–`0008` are immutable after application. See [`codex.md`](codex.md), [`docs/PG-9-ARCHITECTURE.md`](docs/PG-9-ARCHITECTURE.md), and [`docs/PG-9.2-APPLICATION-RUNTIME.md`](docs/PG-9.2-APPLICATION-RUNTIME.md) for detailed evidence and safety boundaries.

## 8. Current migration state and accepted scope exclusions

The latest user-confirmed PG-6 acceptance output reports:

- PG-6.1 preflight passed.
- PG-6.2 file metadata passed; five file metadata records matched their source snapshot.
- PG-6.3 historical blob transfer was explicitly waived by the operator.
- PG-6.4 uploads and approvals passed; the source inventory contained zero upload rows and zero approval-request rows.
- PG-6.5 polls, options, and votes passed; the source inventory contained one poll, three options, and one vote.
- PG-6.6 relationships, sequences, and runtime privileges passed.
- PG-6.7 runtime acceptance passed.

The runtime report included successful checks for application-role identity, PostgreSQL PG-6 table queries, chunked upload, upload completion, file-download integrity, 404 for missing historical payloads, denial of unauthenticated and non-member downloads, and fixture cleanup. It also confirmed that temporary rate-limit rows, sessions, uploads, test blobs, and test records were removed.

**The acceptance summary is a staging migration result, not production cutover approval.** Keep the original per-run reports locally for future audits and do not commit reports containing environment details. The user's report directory is normally under `%LOCALAPPDATA%\XACIONA\PG6-Reports`.

**PG-7 and PG-8 status:** PG-7 security and audit migration is staging-accepted as summarized in Section 7. PG-8 Final acceptance passed on 25 December 2026. The consolidated report is recorded locally at `%LOCALAPPDATA%\XACIONA\PG8-Reports\PG8-final-acceptance-20261225-011310-eff0613c5e.json`; it verified the PG-8.1 through PG-8.7 reports and 455 passing regression tests in offline report-verification mode. Keep detailed phase reports and the consolidated report locally for audit/reference, but do not commit machine-specific reports.

**PG-8 acceptance boundaries:** the controlled PostgreSQL restart/recovery drill was not performed; no indexes or migrations were applied automatically; and the PG-8.7 workload was a synthetic read-only database-layer test, not HTTP/WebSocket end-to-end load testing. These items remain explicit operational follow-ups, not implied accomplishments.

## 9. Security model

XACIONA uses multiple controls. No single control replaces the others.

### 9.1 Passwords and sessions

Password handling uses Argon2 password hashing helpers. Session tokens are random bearer credentials; database records store token hashes rather than raw session tokens. Session expiration and revocation are enforced by application authentication context. WebSocket connections revalidate session state.

### 9.2 TOTP and sensitive actions

Global server administrators must enroll authenticator-app TOTP. Recovery codes are one-time and the database stores their hashes. Sensitive account/admin actions use short-lived, one-use verification grants bound to the user, session, and action/target. Grants are stored as hashes and expire quickly.

The encrypted TOTP material depends on the protected `totp.key` file in the data directory. Do not replace or regenerate this file when encrypted authenticator secrets already exist.

### 9.3 Host, origin, and CSRF controls

The application validates `Host` against `XACIONA_ALLOWED_HOSTS`. State-changing browser requests must satisfy same-origin checks and, for authenticated operations, the session-bound CSRF cookie/header requirement. WebSocket handshakes also require an allowed host, same-origin origin, valid session, and the expected CSRF binding.

Forwarded client-address headers are trusted only from explicitly configured proxy CIDRs. Do not trust arbitrary `X-Forwarded-For` values. See [`docs/security/security-layer-5.md`](docs/security/security-layer-5.md).

### 9.4 Persistent rate limiting

Rate-limit state and failed-verification cooldowns are database-backed and survive application restarts. Identifiers are pseudonymized with HMAC fingerprints using `data/rate_limit.key`; security telemetry is masked and should not contain passwords, TOTP values, cookies, raw session tokens, or full client IP addresses.

The rate-limit key must match its database integrity marker. Restore the key and database from the same backup generation; do not silently create a replacement key when durable rate-limit state already depends on the existing one.

### 9.5 Central audit trail

Security Layer 6 provides structured audit records and HMAC-SHA-256 integrity chaining for chained records, with signed checkpoints and a chain-state MAC. The audit key is stored separately as `data/audit.key`. The key and its matching database snapshot must be backed up together.

The audit chain is tamper-evident, but it does not independently protect against an attacker who controls both the server host and the audit key. Audit metadata is sanitized to exclude sensitive values and unbounded/private content. See [`docs/security/security-layer-6.md`](docs/security/security-layer-6.md).

### 9.6 File policy and restricted uploads

The application validates filenames/extensions and applies approval rules through `app/file_policy.py` and the file-approval routes. Approval is a workflow and authorization decision; it is not a malware-scanning guarantee. Operators should keep file storage private and apply additional endpoint, host, and malware controls appropriate to their deployment.

### 9.7 Security boundaries

- Do not commit `.env` files, database files, private keys, certificates, DPAPI material, upload data, or per-run reports.
- Do not expose local recovery scripts as HTTP endpoints.
- Do not grant the application role migration-owner privileges.
- Do not grant broad access to audit integrity state or migration ledgers.
- Do not bypass failed key verification or audit-chain integrity checks.

See [`SECURITY.md`](SECURITY.md) for the project's security policy and limitations.

## 10. Runtime data, files, and secrets

The data directory is resolved in this order:

1. `XACIONACHAT_DATA` (preferred).
2. `XACIONA_DATA` (compatibility alias).
3. `OFFICECHAT_DATA` (deprecated compatibility fallback retained in configuration code).
4. `./data` (default relative directory).

The SQLite filename remains `officechat.db` for existing-installation compatibility.

Typical runtime layout:

```text
data/
├── officechat.db        # SQLite database (current production/source database)
├── files/               # Physical uploaded file objects, keyed by storage ID
├── uploads_tmp/         # Incomplete/chunked upload objects
├── audit.key            # HMAC audit key; never commit
├── rate_limit.key       # HMAC rate-limit key; never commit
├── totp.key             # Fernet key for encrypted TOTP material; never commit
├── cert.pem             # Optional local HTTPS certificate; never commit
└── key.pem              # Optional local HTTPS private key; never commit
```

Not every installation will have every file. PostgreSQL credentials and DPAPI-protected credential material are provisioned separately by the Windows setup/migration tools and must not be copied into source control.

### Key/database pairing

The following pairs must be treated as one recovery set:

| Key file | Durable state it protects or validates |
|---|---|
| `audit.key` | Audit-chain events, checkpoints, chain state, and audit key marker. |
| `rate_limit.key` | Persistent rate-limit fingerprint compatibility and its key marker. |
| `totp.key` | Decryption of encrypted TOTP authenticator secrets in user records. |

Do not email, paste, upload, or commit these keys. Do not regenerate them to “fix” a mismatch. Restore the matching database and key backup and investigate.

### Filesystem storage

Physical file bytes are separate from database metadata. Back up `files/` and any required upload state as part of the application data recovery plan. For large or high-traffic deployments, plan a dedicated durable storage volume with restrictive ACLs, monitoring, adequate reserve capacity, backups, and tested restore procedures. The current implementation uses a filesystem storage model; an object-storage migration would be a separate engineering change.

## 11. Install and run XACIONA

### 11.1 Windows quick start

The supported one-click Windows path uses 64-bit Windows and Windows PowerShell 5.1.

1. Install/extract the project so `start.bat`, `run.py`, `app/`, `scripts/`, and `requirements.txt` are in the same project root.
2. Double-click `start.bat` (or run it from PowerShell).
3. Allow the bootstrap to create/use the project-local Python environment and install declared dependencies.
4. If PostgreSQL preparation is required by the bootstrap, review its installer/service/database/role/schema checks. A UAC prompt may appear during PostgreSQL service setup or repair.
5. The launcher starts XACIONA after required preparation succeeds.
6. Keep the terminal open while the server is running.

Use the same Windows account that owns the DPAPI-protected credentials used by local migration/provisioning tools.

By default, the launcher uses HTTPS and the default local port is `8484`. A locally generated self-signed certificate may cause a first-use browser warning. For real network deployments, configure trusted certificates and the appropriate proxy/network controls.

### 11.2 Windows launcher options

```powershell
.\start.bat --help
.\start.bat --download-postgresql
.\start.bat --prepare-postgresql
.\start.bat --sqlite-only
```

| Command | Behavior |
|---|---|
| `--help` | Displays launcher options. |
| `--download-postgresql` | Downloads and verifies the pinned PostgreSQL installer; does not install it or start XACIONA. |
| `--prepare-postgresql` | Runs PostgreSQL preparation without starting the application. |
| `--sqlite-only` | Explicitly skips PostgreSQL preparation and starts XACIONA with the SQLite backend. |

The regular bootstrap automatically detects and prepares PostgreSQL 18 unless `--sqlite-only` is explicitly requested. It does not add Python to the machine-wide `PATH`. PostgreSQL preparation does not by itself migrate application records or switch normal application traffic. The application remains on SQLite until the PostgreSQL migration and cutover acceptance phases are complete. Keep the distinction between “PostgreSQL is installed/prepared” and “PostgreSQL is the selected production backend.”

### 11.3 Manual and other-platform startup

For manual or non-Windows startup, use the platform guidance in [`start.sh`](start.sh) and [`GUIDE.md`](GUIDE.md). A basic development launch is:

```bash
python -m venv .venv
# Activate the virtual environment using the command for your shell.
python -m pip install -r requirements.txt
python run.py
```

For local HTTPS, `run.py` supports the HTTPS startup flow used by the Windows launcher. See `python run.py --help` for available runtime options. Do not expose plain HTTP over an untrusted network; the launcher warns that passwords are not encrypted on a non-HTTPS network connection. For a cross-platform container path, see the next section.

### 11.4 Docker Compose deployment

The repository also includes a Dockerfile and `compose.yaml` for Linux-based and cross-platform self-hosting. This path is deliberately SQLite-only: it persists the current production database and related runtime files in the named `xaciona-data` volume. It does not start PostgreSQL or change the PG-10 cutover gate.

The Compose port is bound to `127.0.0.1` by default. For the first start, run `docker compose up` in an attached terminal and complete the interactive administrator setup. After stopping that first run, subsequent starts may use `docker compose up -d`. The persistent volume survives `docker compose down`; do not use `docker compose down --volumes` unless deleting the application data is intended.

See [`docs/DOCKER-DEPLOYMENT.md`](docs/DOCKER-DEPLOYMENT.md) for requirements, first-run setup, host allowlisting, TLS reverse-proxy guidance, and backup notes.

## 12. Configuration reference

Configuration is read from environment variables. XACIONA-prefixed database variable names take precedence over their conventional `DATABASE_*` aliases.

### 12.1 Database selection and connection

| Variable | Default | Purpose |
|---|---|---|
| `XACIONA_DB_BACKEND` / `DATABASE_BACKEND` | `sqlite` | Selects `sqlite` or `postgresql`. |
| `XACIONA_DB_TIMEOUT` / `DATABASE_TIMEOUT` | `15` | SQLite connection timeout in seconds. |
| `XACIONA_DB_HOST` / `DATABASE_HOST` | Driver/platform default | PostgreSQL host/address. |
| `XACIONA_DB_PORT` / `DATABASE_PORT` | `5432` | PostgreSQL port. |
| `XACIONA_DB_NAME` / `DATABASE_NAME` | `xaciona` | PostgreSQL database name. |
| `XACIONA_DB_USER` / `DATABASE_USER` | Empty | PostgreSQL login identity; provision through the supported setup path. |
| `XACIONA_DB_PASSWORD` / `DATABASE_PASSWORD` | Empty | PostgreSQL password. Treat as a secret; never log it. |
| `XACIONA_DB_POOL_MIN` / `DATABASE_POOL_MIN` | `2` | PostgreSQL connection pool minimum. |
| `XACIONA_DB_POOL_MAX` / `DATABASE_POOL_MAX` | `10` | PostgreSQL connection pool maximum. |
| `XACIONA_DB_POOL_TIMEOUT` / `DATABASE_POOL_TIMEOUT` | `10` seconds | PostgreSQL pool acquisition timeout. |
| `XACIONA_DB_POOL_MAX_WAITING` / `DATABASE_POOL_MAX_WAITING` | `2 × pool maximum` | Maximum number of requests allowed to wait for a pool connection. |
| `XACIONA_DB_CONNECT_TIMEOUT` / `DATABASE_CONNECT_TIMEOUT` | `10` seconds | PostgreSQL connection-establishment timeout. |
| `XACIONA_DB_POOL_RECONNECT_TIMEOUT` / `DATABASE_POOL_RECONNECT_TIMEOUT` | `30` seconds | Pool reconnection window. |
| `XACIONA_DB_POOL_CLOSE_TIMEOUT` / `DATABASE_POOL_CLOSE_TIMEOUT` | `5` seconds | Graceful pool shutdown timeout. |
| `XACIONA_DB_POOL_MAX_LIFETIME` / `DATABASE_POOL_MAX_LIFETIME` | `3600` seconds | Maximum physical connection lifetime before recycling. |
| `XACIONA_DB_POOL_MAX_IDLE` / `DATABASE_POOL_MAX_IDLE` | `600` seconds | Maximum idle connection time before recycling. |
| `XACIONA_DB_SSL_MODE` / `DATABASE_SSL_MODE` | Driver default | PostgreSQL SSL mode: `disable`, `allow`, `prefer`, `require`, `verify-ca`, or `verify-full`. |

The password is held in the resolved settings object with its representation excluded; this is not a substitute for using a protected credential source. Do not put production passwords in committed files or support logs.

### 12.2 Data directory

| Variable | Default / priority | Purpose |
|---|---|---|
| `XACIONACHAT_DATA` | Highest priority | Preferred application data directory. |
| `XACIONA_DATA` | Second | Compatibility alias. |
| `OFFICECHAT_DATA` | Deprecated fallback | Retained in code for older installations. |

On the maintainer's current Windows staging host, `XACIONACHAT_DATA` was set to the repository's `data` directory and the old `OFFICECHAT_DATA` process/user/machine settings were removed. A fresh installation should set only the preferred variable when a custom directory is needed.

### 12.3 Network and request security

| Variable | Purpose |
|---|---|
| `XACIONA_ALLOWED_HOSTS` | Comma-separated allowed hostnames/IP addresses; do not include schemes or ports. |
| `XACIONA_TRUSTED_PROXY_CIDRS` | Exact proxy peer IPs/CIDRs whose forwarded client-address information may be trusted. Empty by default. |
| `XACIONA_SETUP_TOKEN` | Optional high-entropy first-run API setup token; remove/disable after bootstrap. |
| `XACIONA_SETUP_ALLOW_REMOTE` | Must be explicitly enabled for remote API setup; loopback-only is the default. |

The launcher adds its detected LAN address to the allowed-host configuration when starting in a network-listening mode. Direct ASGI/container deployments must set their host allowlist explicitly.

### 12.4 Optional Redis

| Variable | Purpose |
|---|---|
| `XACIONA_REDIS_ENABLED` | Explicitly enables the optional Redis ephemeral service. Disabled by default. |
| `XACIONA_REDIS_URL` | Redis URL using a dedicated ACL username and password. Non-loopback connections must use `rediss://` with TLS verification. |
| `XACIONA_REDIS_MAX_CONNECTIONS` | Bounded Redis connection count. |
| `XACIONA_REDIS_CONNECT_TIMEOUT` | Redis connect timeout. |
| `XACIONA_REDIS_SOCKET_TIMEOUT` | Redis operation timeout. |
| `XACIONA_REDIS_KEY_PREFIX` | Short key namespace prefix. |

If Redis is unavailable, database-backed protections remain available. Redis is not a prerequisite for durable correctness.

## 13. Roles and common workflows

XACIONA distinguishes the global server administrator role from group-level membership roles.

| Role | Scope |
|---|---|
| Global server administrator | Manages server accounts, join requests, server settings, groups, restricted-file approvals, monitoring, and security/audit tools. Requires mandatory TOTP. |
| Group admin | Manages membership and roles within their group and moderates its content. |
| Member | Reads and posts in ordinary chat groups. |
| Read only | Reads group content but cannot post. |

A global administrator is not automatically a member of every private group. Membership and role checks still apply to private group content.

Common administrator tasks are documented in [`GUIDE.md`](GUIDE.md), including:

- First administrator setup and mandatory TOTP enrollment.
- Reviewing join requests.
- Creating accounts and groups.
- Managing group membership and roles.
- Reviewing restricted-file upload requests.
- Monitoring storage, users, server activity, rate limits, and audit logs.
- Revoking sessions and helping users recover account access.
- Backing up and updating the application.

## 14. Development setup and tests

### 14.1 Install development dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

On Linux/macOS, activate the virtual environment and install the same requirements file with its Python executable.

### 14.2 Run the test suite

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The public GitHub Actions workflow at [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the SQLite-backed pytest suite on Ubuntu and Windows with Python 3.13 and 3.14, checks browser JavaScript syntax with Node.js, validates the Docker Compose configuration, and builds the SQLite-first container image. Each Python job uploads JUnit test results and an application coverage report as downloadable workflow artifacts. Visitors can view the latest run and its results from the repository **Actions** tab or the CI badge above.

This is continuous integration, not a deployment pipeline. Public CI uses isolated test data and SQLite; PostgreSQL staging acceptance, DPAPI-backed credentials, Windows PostgreSQL service operations, backup/restore drills, physical-device/LAN tests, and production cutover are operator-controlled checks and are **not run by public CI**. The workflow does not access staging/production databases, publish images, deploy servers, or authorize PG-10.

### 14.3 CI and container validation

Every push and pull request runs the Python test matrix, browser JavaScript syntax checks, and Docker configuration/image-build validation. The Python jobs publish JUnit and coverage artifacts for visitors and contributors. No release publishing, server deployment, staging-database access, or production migration is wired into GitHub Actions.

Run a focused test module while developing:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\test_05_rate_limits.py
.\.venv\Scripts\python.exe -m pytest -q tests\test_14_security_audit.py
.\.venv\Scripts\python.exe -m pytest -q tests\test_17_file_upload_approvals.py
```

Use the test modules relevant to the code being changed. A targeted test pass is not the same as a full-suite pass. Record the exact command and result in the change description.

### 14.4 Development practices

- Preserve the existing application route and service boundaries unless a change requires otherwise.
- Keep database backend behavior behind `app/db.py` and `app/database/` contracts.
- Use forward-only, versioned PostgreSQL migrations; never rewrite a migration already applied to a database.
- Use parameterized SQL.
- Exercise transaction rollback, concurrency, and cleanup for stateful changes.
- Do not use Redis as the only copy of durable state.
- Do not modify frontend assets during backend-only database phases unless explicitly part of the task.
- Keep generated reports, credentials, database files, and test uploads out of Git.

## 15. Repository layout

```text
Xaciona/
├── .github/
│   └── workflows/ci.yml         # Cross-platform tests and container-build validation
├── app/
│   ├── main.py                 # FastAPI application composition and route registration
│   ├── lifecycle.py            # Startup, maintenance, and shutdown lifecycle
│   ├── db.py                   # Stable database facade
│   ├── config.py               # Application/data/storage constants
│   ├── audit.py                # Structured audit log and HMAC chain
│   ├── auth_context.py         # Session and user authentication context
│   ├── chat_services.py        # Shared conversation/message services
│   ├── rate_limit.py           # Persistent rate limiting
│   ├── rate_limit_helpers.py   # Route-level rate-limit integration
│   ├── security.py             # Password/token security helpers
│   ├── security_factors.py     # TOTP, recovery codes, and step-up grants
│   ├── request_security.py     # Host/origin/CSRF/setup protections
│   ├── redis_ephemeral.py      # Optional ephemeral Redis integration
│   ├── file_policy.py          # File type and approval policy
│   ├── hub.py                  # Live WebSocket connection hub
│   ├── database/               # Backend selection, contracts, adapters, migrations
│   ├── routes/                 # HTTP and WebSocket domain routes
│   └── static/                 # Browser UI and static assets
├── scripts/
│   ├── bootstrap/              # Platform startup/bootstrap scripts
│   └── database/               # Database migration and validation entry points
├── tools/                      # Local operator/security utilities
│   └── diagnostics/             # Read-only PG-6 storage diagnostic and usage notes
├── tests/                      # Application, security, database, and integration tests
├── docs/
│   ├── architecture/            # Architecture and backend documentation
│   ├── security/                # Security-layer implementation notes
│   ├── account-management/      # Account lifecycle documentation
│   └── ...                      # Migration reports, runbooks, and implementation notes
├── data/                        # Local runtime data (ignored by Git except .gitkeep)
├── Dockerfile                   # Unprivileged SQLite-first container image
├── compose.yaml                 # Loopback-bound Docker Compose deployment
├── run.py                       # Application command-line launcher
├── start.bat                    # Windows one-click bootstrap/start
├── start.sh                     # Unix-like launcher
├── GUIDE.md                     # Administrator guide
├── SECURITY.md                  # Security policy and limitations
├── CONTRIBUTING.md              # Contribution process
├── requirements.txt             # Runtime dependencies
└── requirements-dev.txt         # Development/test dependencies
```

## 16. Backup, restore, and recovery

A useful backup is a **consistent recovery set**, not just a copy of one database file.

For the current SQLite production deployment, coordinate backups of:

- `data/officechat.db`.
- `data/files/` and any required upload state.
- `data/audit.key`.
- `data/rate_limit.key`.
- `data/totp.key`.
- Any operator-managed TLS certificate/private key needed for the deployment.
- Relevant deployment configuration and a record of the application version.

For PostgreSQL deployments, use PostgreSQL-consistent backup/restore procedures and preserve the matching external key files and filesystem objects. Do not copy a live PostgreSQL data directory as if it were an ordinary set of application files. Use database-native backup tooling and test restores.

After restoring, verify:

1. The restored database opens and passes its health check.
2. Audit key integrity and audit-chain verification succeed.
3. Rate-limit key integrity succeeds.
4. Existing encrypted TOTP secrets can be decrypted.
5. File metadata and physical object availability are reconciled.
6. The application starts with the expected backend and data directory.
7. Login, upload/download, and critical administrator workflows work.

Do not rotate security keys as a substitute for restoring the correct key/database pair.

## 17. Operations and troubleshooting

### Application does not start

- Read the first actionable error in the terminal; do not assume a browser timeout is the root cause.
- Confirm the selected database backend and its connection settings.
- Confirm the database service is running and the configured database is reachable.
- Confirm the XACIONA data directory is correct and accessible by the service account.
- If audit/rate-limit key verification fails, restore the matching key/database backup; do not create a new key to bypass the check.

### PostgreSQL is installed but XACIONA still uses SQLite

PostgreSQL preparation and application-backend selection are separate. Check `XACIONA_DB_BACKEND` / `DATABASE_BACKEND`. The default is `sqlite`. Do not select the staging database for production before the PG-10 cutover process is authorized.

### Upload or download fails

- Check free disk space and the configured storage quota.
- Confirm the `files/` and `uploads_tmp/` paths exist and are writable by the application service identity.
- Review upload size/concurrency limits and stale-upload cleanup.
- Confirm the file metadata record exists and that the physical storage object is present.
- For restricted file types, review the approval workflow.
- A metadata record without its physical payload is not a recoverable file. XACIONA should not fabricate an empty replacement object.

### Redis is unavailable

Redis is optional. Confirm that `XACIONA_REDIS_ENABLED` was intentionally set, the URL uses a dedicated ACL user, and non-loopback connections use TLS. Database-backed controls should remain active when Redis is unavailable. Do not move durable data into Redis to work around a connection problem.

### PostgreSQL migration fails

- Preserve the original dry-run/apply/verify reports.
- Do not rerun a committed `-Apply` operation.
- Use the relevant phase's `-VerifyOnly` workflow after correcting a runtime or permission issue.
- Do not use broad grants as a shortcut; identify the exact missing table/column/sequence/function privilege.
- Keep SQLite unchanged and cutover disabled while reconciling.

## 18. Known limitations and design boundaries

- **Not end-to-end encrypted:** the server can access message contents and ordinary uploaded files. The current implementation does not application-encrypt those contents at rest.
- **Operator-controlled security:** host OS, network, TLS, reverse proxy, database, filesystem, backups, and administrator accounts remain part of the trusted computing base.
- **Local audit key trust boundary:** the HMAC audit chain is tamper-evident, but an attacker controlling both the host and the audit key may be able to defeat local verification. Consider protected/off-host backup and independent monitoring for stronger assurance.
- **Historical PG-6 attachment exclusion:** five legacy file payloads were missing and explicitly excluded from migration. Metadata was preserved; content was not. The migration report records this scope exclusion.
- **Redis is optional and non-authoritative:** Redis outages must not remove durable database protections or records.
- **Production migration is not complete:** PG-3 through PG-8 staging acceptance and PG-9.1/PG-9.2 acceptance do not authorize a production database switch. PG-9.2 disposable PostgreSQL application runtime acceptance passed, including administrator deletion and member self-deletion. PG-9.3 host recovery acceptance and the remaining PG-9 gates are outstanding. PG-10 production cutover requires separate explicit authorization. The target PostgreSQL architecture has not been proven under live production traffic; no production PostgreSQL load test or cutover has occurred.
- **PG-8 acceptance boundaries:** the controlled PostgreSQL restart/recovery drill was not performed; PG-8 did not automatically apply index changes or migrations; and PG-8.7 covered synthetic read-only database-layer load, not HTTP/WebSocket end-to-end traffic.
- **Container deployment boundary:** the provided Compose deployment uses SQLite and is an additional packaging path, not a PostgreSQL production deployment. The CI workflow verifies the Python tests, browser JavaScript syntax, Compose configuration and image build; it does not publish images or deploy to production.
- **No malware-scanning guarantee:** restricted-file approval is a policy workflow, not proof that an uploaded file is safe.

## 19. Contributing

Before making a change:

1. Read [`CONTRIBUTING.md`](CONTRIBUTING.md), this README, and the relevant design/security document.
2. Identify the application and data ownership boundaries affected by the change.
3. Add or update focused tests for success, failure, authorization, rollback, and cleanup paths.
4. For schema changes, add a forward-only versioned migration and verify upgrade behavior from the previous schema version.
5. Run the relevant tests and record what actually passed.
6. Keep secrets, user data, local databases, physical uploads, and generated reports out of commits.

For database work, document source/target assumptions, transaction boundaries, idempotency, reconciliation strategy, runtime permissions, and the rollback/recovery plan.

## 20. Security reporting

Read [`SECURITY.md`](SECURITY.md) before reporting a vulnerability. Do not publish credentials, keys, session tokens, private user data, real uploaded files, or unredacted audit records in an issue or support conversation. Provide a minimal reproduction and sanitized logs where possible.

## 21. License

See [`LICENSE.md`](LICENSE.md) for the project's license terms.
