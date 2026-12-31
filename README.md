<div align="center">
  <img src="assets/logo.png" alt="XACIONA logo" width="120" style="width: 120px; max-width: 25%; height: auto;">
  
  <h1>XACIONA</h1>
  <p><strong>XACIONA is a self-hosted messaging and collaboration platform for teams that want to operate their own workspace.</strong> It brings direct conversations, group messaging, file sharing, polls, account management, and administrator security controls into one browser-based application.</p>
  <p>Use XACIONA to keep team communication and shared files on infrastructure you control. The server owner manages access, storage, and security settings. The application is built with Python and FastAPI and uses PostgreSQL 18 by default for new installations.</p>
  <h2>Deployment and administration</h2>
  <p>Start with the <a href="docs/GUIDE.md">Guide</a> for deployment links, first launch, and administrator workflows. Choose the deployment path that fits your environment.</p>
  <p><a href="docs/WINDOWS-NATIVE-POSTGRESQL.md">Native Windows deployment</a> uses <code>start.bat</code> to provision a private PostgreSQL instance. Docker and a system PostgreSQL installation are unnecessary.</p>
  <p><a href="docs/DOCKER-DEPLOYMENT.md">Docker Compose deployment</a> covers setup, HTTPS, external PostgreSQL, and recovery.</p>
  <p><a href="docs/SQLITE-TO-POSTGRESQL.md">SQLite migration</a> explains how to explicitly migrate an existing installation. Existing data is preserved during a fresh installation.</p>
</div>

> [!IMPORTANT]
> **PostgreSQL 18 is the default application database for new installations.**
> The Windows launcher provisions a private PostgreSQL instance automatically.
> Docker Compose is available for container deployments. SQLite is an explicit
> legacy option with `start.bat --sqlite-only`. Existing SQLite data is preserved
> and requires the [explicit migration procedure](docs/SQLITE-TO-POSTGRESQL.md).
> Historical migration evidence and outstanding operational approvals are recorded
> in the [migration roadmap](docs/POSTGRESQL-MIGRATION-ROADMAP.md).
> The PostgreSQL default does not authorize a production cutover or retire
> existing SQLite installations. PG-9 operational acceptance and PG-12
> retirement remain gated.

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

For administrator instructions and current UI workflows, see [`docs/GUIDE.md`](docs/GUIDE.md). For the implementation’s security controls and limitations, see [`SECURITY.md`](SECURITY.md) and [`docs/security/`](docs/security/).

## 4. How XACIONA works

This section describes the principal runtime path from launching the server to handling requests and maintaining stored state.

### 4.1 Startup and application lifecycle

The normal Windows entry point is `start.bat`. It prepares the local Python environment, provisions or resumes the private native PostgreSQL installation, and starts the application with the restricted database role. Existing SQLite data is not imported automatically.

The Windows PostgreSQL launcher manages the private database and starts the HTTPS application. `run.py` supports explicit legacy and configured development startup. FastAPI application composition is in `app/main.py`; startup and shutdown behavior is in `app/lifecycle.py`.

During the FastAPI lifespan, XACIONA:

1. Resolves the selected database backend and initializes its schema/migrations.
2. Runs a database health check and refuses startup if the selected database is unhealthy.
3. Initializes and verifies the audit key and audit-chain state.
4. Initializes and verifies the persistent rate-limit key.
5. Attempts to initialize optional Redis ephemeral services when explicitly enabled.
6. Creates bounded semaphores used for upload chunks and signup request bodies.
7. Starts periodic maintenance unless `XACIONA_DISABLE_BACKGROUND_MAINTENANCE` disables it.

On shutdown, XACIONA cancels maintenance, closes active WebSocket connections, clears runtime semaphores, closes Redis resources, and closes the selected database backend/pool.

PostgreSQL is the default backend. SQLite requires explicit selection. PostgreSQL failures stop startup without falling back to SQLite.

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

File access is authorized by the application; a storage path is not intended to be a public URL. The file policy in `app/file_policy.py` decides which file types may follow the ordinary attachment path and which require a restricted-file approval workflow. See `docs/GUIDE.md` for the operator approval flow.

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

The diagram shows the application architecture. New installations use PostgreSQL. Existing SQLite installations remain independent until an explicitly authorized migration; the engines are never dual-writers.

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

### 6.2 Installation and historical migration roles

| System | Current role | Authority |
|---|---|---|
| SQLite `officechat.db` | Explicit legacy installation | Remains unchanged until an owner-authorized migration. |
| PostgreSQL 18 | Default new installation | Owns application records in a fresh installation. Historical staging targets are separate. |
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

Redis is optional for a single worker and explicitly enabled with `XACIONA_REDIS_ENABLED` and `XACIONA_REDIS_URL`. It provides a secondary store for disposable authentication counters and challenge metadata. Shared WebSocket admission requires Redis and fails closed when it is unavailable. Non-loopback Redis connections require TLS and a dedicated ACL user. See [WebSocket resource protection](docs/WEBSOCKET-SECURITY.md) for worker configuration and delivery limits.

Redis does not own durable users, sessions, TOTP secrets, messages, files metadata, uploads, approvals, polls, votes, rate-limit durable state, or audit history.

## 7. PostgreSQL modernization roadmap

The following phase records describe the historical migration programme. New installations use PostgreSQL 18. Operational acceptance and authorization for a particular existing installation remain separate.

The PG labels are project migration milestones, not application security-layer numbers.

| Phase | Scope | Current status |
|---|---|---|
| PG-3 | PostgreSQL backend, schema, SQL compatibility, migrations, pooling, and role separation | **Complete — staging accepted.** |
| PG-4 | Users, authentication records, join requests, settings, sessions, and account state | **Complete — staging accepted.** |
| PG-5 | Groups, memberships, conversations, messages, and message-level state | **Complete — staging accepted.** |
| PG-6 | File metadata, uploads, approvals, polls, options, and votes | **Complete with the explicit PG-6.3 waiver:** five unavailable historical file payloads were not transferred; their metadata and message references were preserved. Their identities are now independently reconciled in PG-9.3. |
| PG-7 | Security state, rate limits, recovery state, cryptographic continuity, and audit history | **Complete — staging accepted.** |
| PG-8 | PostgreSQL connection-pool configuration, lifecycle, health, observability, query/index profiling, and database-layer load | **Complete — staging accepted.** The PG-8.7 workload was database-layer testing, not HTTP/WebSocket end-to-end load testing. |
| PG-9 | SQLite-to-PostgreSQL migration utility and operational readiness (PG-9.1–PG-9.6) | **In progress — PG-9.1–9.3 accepted; PG-9.4 host acceptance and PG-9.6 consolidation pending. PG-9.5 disposable technical testing passed.** |
| PG-10 | Full regression testing and controlled production cutover | **Engineering and disposable rehearsals implemented. WP-7 accepted within its limited source scope. Production cutover not authorized.** |
| PG-11 | PostgreSQL backup and recovery management | **Implemented and tested on disposable PostgreSQL 18. Operational policies and scheduling require owner approval.** |
| PG-12 | SQLite legacy-mode retirement (optional) | **Blocked pending production cutover and recovery acceptance. Legacy compatibility remains available.** |

### PG-9 — Cross-system migration and operational readiness

| Subphase | Scope | Status |
|---|---|---|
| PG-9.1 | Cross-system evidence, migration ledger, schema/integrity checks, drift inventory, scoped administrator operations | **Accepted.** Historical report recorded ledger version `0005` at its point in time. |
| PG-9.2 | Application runtime acceptance on a generated disposable PostgreSQL clone using `xaciona_app` | **Accepted — 22 passed, 0 failed, 0 errors, 0 skipped; migrations 0001–0008 verified on the disposable clone; zero known runtime gaps.** |
| PG-9.3 | PostgreSQL backup/restore, key and durable-data continuity, PG-6 waiver identity reconciliation, controlled pool recovery | **Accepted — final backup/restore report status `passed`; controlled restart drill passed.** |
| PG-9.4 | Operational readiness: service health, credentials, monitoring, alerts, diagnostics, capacity and runbooks | **Implementation delivered for PG-9.4.1–9.4.6; Windows execution, operator policy, alert delivery, integrity/retention evidence, worker/runbook review, drills and sign-off pending.** |

The detailed Windows operator procedure is [`docs/PG-9.4-HOST-EXECUTION-CHECKLIST.md`](docs/PG-9.4-HOST-EXECUTION-CHECKLIST.md). It covers the local staging inventory, DPAPI identity verification, policy completion, evidence capture, non-destructive drills and final consolidated acceptance.
| PG-9.5 | HTTP/WebSocket application load and soak testing | **Disposable technical tests passed; operational acceptance pending.** |
| PG-9.6 | Consolidated PG-9 acceptance and migration closure | **Pending accepted prerequisite evidence and owner approval.** |

### PG-9.2 accepted runtime evidence

The accepted run used `xaciona_pg42_test` as a read-only staging baseline at migrations `0001`–`0006`. It created `xaciona_pg92_runtime_c0ea858d9c84_test`, applied migrations `0007` and `0008` transactionally as `xaciona_migrator`, and ran the application runtime suite as `xaciona_app`. The disposable ledger contained `0001`–`0008` and no pending migrations. The runtime suite passed **22 tests, with zero failures, errors, skips or known runtime gaps**. The report is `PG92-runtime-20261228-095331-209-c0ea858d9c84.json` under `%LOCALAPPDATA%\XACIONA\PG9-Reports`.

The run verified scoped administrator create/update/password-reset/delete operations, registration-request cleanup, least-privilege permissions, member password change, TOTP enrollment/disable, and member self-deletion with dependent-row cleanup. Migrations `0007` and `0008` were applied only to the disposable runtime clone. The report records that staging and production SQLite were not modified and that the disposable database and temporary files were removed.

### PG-9.3 accepted backup/restore and restart evidence

The final accepted recovery report is `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`, stored locally under `%LOCALAPPDATA%\XACIONA\PG9-Reports`. It records `status=passed` for source staging database `xaciona_pg42_test` and disposable restore target `xaciona_pg93_restore_f1949fd1bc2d_test`.

- A custom-format PostgreSQL backup was created: **762,905 bytes**, SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`.
- All **34 tables** were restored; no table-count differences were reported.
- The source and restored migration ledgers matched exactly at `0006` (six applied migrations, zero mismatch). The application registry's latest migration was `0008`, with `0007` and `0008` remaining pending on staging. That is an expected valid staging prefix, not a restore failure.
- The audit chain and cryptographic key markers verified; **two TOTP ciphertexts** were successfully decrypted with the restored key bundle.
- The durable-data manifest matched: three entries, 108 bytes, zero mismatches.
- The five currently missing file payloads matched all five historical PG-6.3 operator-waiver identities using SHA-256 of the UTF-8 file ID. The identity manifest SHA-256 is `ccbbac46d9ebe4e167788284d989be6d7a920ae037624357cb81cb3ab335476f`. There were **zero unclassified missing payloads, zero orphaned payloads and zero size mismatches**. Raw file IDs are not included in the manifest or reports. The unavailable payload bytes remain excluded; they were not recreated.
- The accepted restart-drill report is `PG93-restart-drill-20261228-110915-809-ce094c86da33.json`. It confirms the postmaster start time changed, PostgreSQL accepted connections, the existing application pool reconnected, a read-only query succeeded and the table-count snapshot was unchanged. The operator performed the service restart; the utility issued no service restart and no database writes.

The final runner printed `PG-9.3 BACKUP/RESTORE AND RECOVERY ACCEPTANCE PASSED`. Source staging, source files, source key files and production SQLite remained unchanged. Production cutover remained unauthorized. Detailed machine-specific reports stay under `%LOCALAPPDATA%\XACIONA\PG9-Reports` and must not be committed to Git.

## 8. Historical migration evidence and scope exclusions

The latest PG-9.2 runtime acceptance verified the application on a disposable database at migrations `0001`–`0008`. The live staging baseline used by PG-9.3 was independently read and verified at `0001`–`0006`. The fact that the current application registry contains `0007` and `0008` does not require those migrations to be applied to staging for backup/restore acceptance: PG-9.3 requires a contiguous, checksum-valid applied prefix and an exact source-to-restore ledger match.

The PG-6.3 file-payload transfer waiver remains a real scope exclusion. Five legacy payload contents were unavailable and were not transferred. The five metadata rows and associated message references remain. PG-9.3 now independently verifies the exact identities of those five missing records against `scripts/database/pg6_waived_file_payloads.json`; a count-only match is rejected and any unknown missing ID blocks recovery acceptance. The manifest contains SHA-256 identities rather than raw file IDs. No claim is made that the excluded file contents were recovered.

Machine-specific acceptance reports, PostgreSQL dumps, SQLite databases, key files, backup bundles, generated logs containing environment details and secrets must remain outside source control. Preserve the report files locally for audit/reference.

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
├── officechat.db        # legacy SQLite database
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

The Windows launcher requires 64-bit Windows, Windows PowerShell 5.1 and internet access on first use. Docker and a system PostgreSQL installation are unnecessary.

1. Extract or clone the repository. Double-click `start.bat`.
2. The launcher provisions a private PostgreSQL 18.7 cluster for the current Windows user. It prompts for the first administrator's credentials in the console.
3. Open [https://xaciona.local:8484/](https://xaciona.local:8484/) in your normal browser. The first launch asks for consent to trust the installation's web CA. Press Ctrl+C or use `start.bat --stop` to stop the application and its private database.

Existing SQLite data is preserved while the default launcher creates or resumes a separate PostgreSQL installation. Use `--sqlite-only` to run the legacy installation. Transferring its data requires the [migration procedure](docs/SQLITE-TO-POSTGRESQL.md). The launcher does not change the Windows PostgreSQL service.

### 11.2 Windows launcher options

```powershell
.\start.bat --help
.\start.bat --check
.\start.bat --status
.\start.bat --stop
.\start.bat --prepare-postgresql
.\start.bat --sqlite-only
.\start.bat --lan
.\start.bat --disable-lan
.\start.bat --create-admin
.\start.bat --compose
```

| Command | Behavior |
|---|---|
| `--help` | Displays launcher options. |
| `--check` | Checks whether the native installation marker exists. |
| `--status` / `--stop` | Inspect or gracefully stop the private instance. |
| `--prepare-postgresql` | Provisions or verifies the private native database without starting the application. |
| `--create-admin` | Explicitly provisions the first administrator if none exists. |
| `--compose` | Starts the optional Docker Compose deployment. |
| `--lan` / `--disable-lan` | Opt in to private-subnet HTTPS or remove the managed firewall rules after stopping. See the [LAN guide](docs/WINDOWS-NATIVE-POSTGRESQL.md#optional-private-lan-access). |
| `--sqlite-only` | Explicitly skips PostgreSQL preparation and starts XACIONA with the SQLite backend. |

The native installation defaults to `%LOCALAPPDATA%\XACIONA\native-postgresql`. Set `XACIONA_NATIVE_HOME` to a separate absolute path to select another installation. The directory is created with a protected Windows DACL. The launcher verifies the pinned EDB archive, creates a loopback-only cluster on a private port, and protects its credentials with Windows CurrentUser DPAPI. PostgreSQL uses installation-specific TLS and the application connects as `xaciona_app` with `verify-full`. Existing SQLite data is never imported automatically. See [native Windows deployment and recovery](docs/WINDOWS-NATIVE-POSTGRESQL.md).

### 11.3 Manual and other-platform startup

For manual or non-Windows startup, use the platform guidance in [`start.sh`](start.sh) and [`docs/GUIDE.md`](docs/GUIDE.md). A basic development launch is:

```bash
python -m venv .venv
# Activate the virtual environment using the command for your shell.
python -m pip install -r requirements.txt
python run.py
```

For legacy SQLite HTTPS, use `start.bat --sqlite-only`. Manual PostgreSQL startup requires an explicitly provisioned target, role, TLS and matching storage. See `python run.py --help` for runtime options. Do not expose plain HTTP over an untrusted network. The container deployment uses a trusted HTTPS reverse proxy for remote access.

### 11.4 Docker Compose deployment

The default `compose.yaml` provisions PostgreSQL 18, restricted database roles, verified TLS and persistent application storage. Existing SQLite installations remain supported through the explicit migration procedure. The PG-10 production cutover gate remains separate.

The Compose port is bound to `127.0.0.1` by default. Run setup and use its printed project name with `docker compose -p PROJECT` for administration. Volumes survive `docker compose down`; `docker compose down --volumes` destroys installation data and secrets.

See [`docs/DOCKER-DEPLOYMENT.md`](docs/DOCKER-DEPLOYMENT.md) for requirements, first-run setup, host allowlisting, TLS reverse-proxy guidance, and backup notes.

## 12. Configuration reference

Configuration is read from environment variables. XACIONA-prefixed database variable names take precedence over their conventional `DATABASE_*` aliases.

### 12.1 Database selection and connection

| Variable | Default | Purpose |
|---|---|---|
| `XACIONA_DB_BACKEND` / `DATABASE_BACKEND` | `sqlite` | Selects `sqlite` or `postgresql`. |
| `XACIONA_POSTGRES_DATA` | Unset | Dedicated PostgreSQL application-data directory. Takes precedence over `XACIONACHAT_DATA` in PostgreSQL mode only. |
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

Common administrator tasks are documented in [`docs/GUIDE.md`](docs/GUIDE.md), including:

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

The GitHub Actions workflow at [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the full pytest suite on Ubuntu and Windows with Python 3.13 and 3.14, and validates that the Docker image builds. It is a continuous-integration check only; it does not publish an image or deploy to production.

### 14.3 CI and container validation

Every push and pull request runs the cross-platform test matrix and a Docker image build. Production deployment and image publication are intentionally not automated while PG-9 operational-readiness work and the PG-10 cutover authorization remain outstanding.

Run a focused test module while developing:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\test_05_rate_limits.py
.\.venv\Scripts\python.exe -m pytest -q tests\test_14_security_audit.py
.\.venv\Scripts\python.exe -m pytest -q tests\test_17_file_upload_approvals.py
```

Use the test modules relevant to the code being changed. A targeted test pass is not the same as a full-suite pass. Record the exact command and result in the change description.

### 14.3 Development practices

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
│   ├── GUIDE.md                 # Administrator guide
│   ├── development/             # Developer handoff
│   ├── security/                # Security-layer implementation notes
│   ├── account-management/      # Account lifecycle documentation
│   └── ...                      # Migration reports, runbooks, and implementation notes
├── data/                        # Local runtime data (ignored by Git except .gitkeep)
├── Dockerfile                   # Unprivileged PostgreSQL-first container image
├── compose.yaml                 # Loopback-bound Docker Compose deployment
├── run.py                       # Application command-line launcher
├── start.bat                    # Windows one-click bootstrap/start
├── start.sh                     # Unix-like launcher
├── SECURITY.md                  # Security policy and limitations
├── CONTRIBUTING.md              # Contribution process
├── requirements.txt             # Runtime dependencies
└── requirements-dev.txt         # Development/test dependencies
```

## 16. Backup, restore, and recovery

A useful backup is a **consistent recovery set**, not just a copy of one database file.

For a legacy SQLite deployment, coordinate backups of:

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


### PG-9.3 staging backup/restore acceptance

On 28 December 2026, the local PostgreSQL staging target `xaciona_pg42_test` passed the PG-9.3 disposable backup/restore acceptance. The accepted custom-format backup was 762,905 bytes (SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`). The restored database contained 34 tables and matched the source's six applied migrations (`0001`–`0006`) exactly. The audit chain and cryptographic key markers verified, two TOTP ciphertexts decrypted, and the durable-data manifest matched.

The same acceptance reconciled all five missing legacy file payload identities against the explicit PG-6.3 operator-waiver manifest; there were no unclassified missing payloads, orphaned payloads or size mismatches. These five payload contents remain unavailable and excluded; identity reconciliation does not mean their bytes were recovered. The controlled restart report verified recovery of the existing application connection pool after an operator-performed PostgreSQL restart, successful read-only query, and unchanged table-count snapshot.

This is staging recovery evidence only. It does not constitute production backup scheduling, point-in-time recovery/replication design, production cutover authorization, or completion of PG-11. See [`docs/PG-9.3-DISASTER-RECOVERY.md`](docs/PG-9.3-DISASTER-RECOVERY.md) and [`docs/PG-9.3-ACCEPTANCE.md`](docs/PG-9.3-ACCEPTANCE.md).

## 17. Operations and troubleshooting

### Application does not start

- Read the first actionable error in the terminal; do not assume a browser timeout is the root cause.
- Confirm the selected database backend and its connection settings.
- Confirm the database service is running and the configured database is reachable.
- Confirm the XACIONA data directory is correct and accessible by the service account.
- If audit/rate-limit key verification fails, restore the matching key/database backup; do not create a new key to bypass the check.

### PostgreSQL is installed but XACIONA still uses SQLite

The default backend is PostgreSQL. Use `start.bat --sqlite-only` for the separate legacy installation. A configured external PostgreSQL deployment requires its own restricted role and verified TLS. Never point a new installation at an operational staging database.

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
- **Historical deployment acceptance:** PG-9.1, PG-9.2 and PG-9.3 are accepted on isolated staging/disposable targets, but PG-9.4.1–PG-9.4.6 implementation is now present: read-only staging inventory, consolidated threshold/alert policy checks, DPAPI credential evidence validation, TLS/retention/integrity policy checks, worker-aware capacity/runbook checks, and eight-drill/final-approval validation. PG-9.4 remains operationally open: Windows host execution, policy/owner approvals, actual alert delivery, retention/legal-hold and integrity evidence, worker-topology confirmation, runbook reviews, drills and consolidated sign-off are still required. PG-9.5 disposable technical load and soak testing passed; PG-9.6 consolidated acceptance remains pending. PG-10 production cutover remains a separate, unauthorized gate and requires explicit authorization. These records do not establish a production cutover for an existing installation.
- **Load-testing boundary:** PG-8.7 covered synthetic read-only database-layer load, not HTTP/WebSocket end-to-end traffic. PG-9.5 subsequently completed disposable application-level validation. PG-9.3's controlled restart drill validates staging pool recovery, not production high availability.
- **Container deployment:** New Compose installations use PostgreSQL 18. Existing installations require an explicit migration; production cutover remains separately authorized.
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

### Public GitHub Actions CI scope

The GitHub Actions workflow runs SQLite compatibility tests, PostgreSQL 18 Compose integration checks and browser syntax validation. It uploads JUnit and coverage reports.

PostgreSQL application runtime acceptance, PostgreSQL backup/restore, local Windows DPAPI credential access, PostgreSQL Windows service/restart drills, and production database operations are **not run by public CI**. Those checks require operator-managed local staging infrastructure and remain separate manual acceptance gates. Public CI does not publish container images or deploy to production.

Visitors can inspect individual runs, job logs, and the JUnit/coverage artifacts in the [GitHub Actions workflow history](https://github.com/darshseraphic/Xaciona/actions/workflows/ci.yml).
