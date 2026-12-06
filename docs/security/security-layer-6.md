# Security Layer 6 — Security Audit Logging

**Priority:** High  
**Status:** Initial implementation delivered; coverage expansion and operational hardening remain in progress.  
**Storage:** Existing SQLite database plus a separate local HMAC key at `data/audit.key`.  
**Default retention:** 365 days for the central audit trail.

## 1. Purpose

Security Layer 6 provides a central, privacy-conscious record of important security events. It builds on the audit helper already used by Security Layer 4 and adds a shared audit writer, structured event fields, severity classification, tamper-evident event chaining, integrity checkpoints, administrator search and export endpoints, security alerts, and an administrator audit console.

The existing Layer 3 `security_events` table remains separate. It continues to serve rate-limit telemetry and its existing 30-day retention. Relevant rate-limit events are also summarized into the central Layer 6 trail.

## 2. Implemented in this release

### Central event writer

`app/audit.py` provides the central event writer and the following controls:

- Structured event type, action scope, result, severity, actor, target, source, correlation ID, resource reference, reason code, and metadata.
- Severity levels: `informational`, `low`, `medium`, `high`, and `critical`.
- Metadata filtering, field limits, nested-value limits, and control-character removal.
- Sensitive metadata-key filtering for passwords, secrets, tokens, cookies, authorization data, CSRF values, recovery codes, TOTP data, credentials, private keys, session identifiers, one-time codes, and OTP values.
- IPv4 source addresses are masked to `/24`; IPv6 source addresses are masked to `/64`.
- Session identifiers are represented by a keyed HMAC fingerprint. Raw session tokens are not written to the audit table.
- Actor and target username/ID snapshots preserve attribution if a user is later deleted and foreign-key values are set to `NULL`.

The logger must not receive or store passwords, authenticator values, recovery-code plaintext, session tokens, CSRF tokens, setup tokens, encryption keys, private message bodies, or uploaded file contents. Callers should pass only the minimum event metadata needed for investigation.

### Event coverage

The first implementation connects central audit logging to the existing security-sensitive operations, including:

- Successful and failed password/second-factor login, recovery-code login, and logout.
- Password changes, account deletion/deactivation, administrator account creation/deletion/update, administrator password resets, and role changes.
- TOTP enrollment, completion, disablement, recovery-code regeneration, and step-up verification/grant operations.
- Session revocation and revocation of other sessions.
- Administrator group management and join-request decisions.
- Host-header rejection, Origin validation failure, CSRF rejection, administrator-2FA enforcement rejection, and request-rate-limit rejection.
- Layer 3 throttling and cooldown events.
- Audit-console event viewing, integrity checks, alert viewing/acknowledgement, and exports.

This is not yet exhaustive coverage of every file, upload, group, and application-security outcome. Additional Layer 6 coverage can be added as Security Layer 7 and later layers are implemented.

### Tamper-evident event chain

Each new event is authenticated with HMAC-SHA-256 and includes the previous event hash. A separately stored authenticated chain-state record maintains the current high-water event ID and chain head. Event IDs advance from that high-water mark so they are not reused when retention removes every stored event row.

The HMAC key is stored in `data/audit.key`. The database also stores a key-binding verifier so a missing or replaced key is detected. On a fresh installation the key is generated once. If audit chain/checkpoint state already exists and the key is missing, startup refuses to silently create a replacement key.

Existing audit rows created before Layer 6 are covered by a signed migration-baseline checkpoint. Those pre-existing rows were not individually chained at the time they were created; the baseline protects their aggregate contents from undetected alteration after migration, subject to the limitations below.

### Integrity checkpoints and retention

- Signed checkpoints anchor the legacy migration baseline and later retention boundaries.
- Integrity verification checks the database key binding, checkpoint signatures and order, migration baseline, retained event hashes, and authenticated chain tail.
- The 365-day retention process verifies the chain before pruning.
- If verification fails, cleanup preserves the audit rows and reports the issue in the server log.
- The legacy migration prefix is not partially pruned: it is retained until the complete baseline prefix is eligible for cleanup, so its aggregate migration digest remains meaningful.
- Retention records a signed checkpoint before deleting an expired prefix.

### Security alerts

High-risk and critical outcomes can create administrator alerts. The first release automatically raises alerts for critical events and selected high-severity denied/failure events. Some high-volume authentication and request-validation failures are deliberately excluded from per-event alerts to reduce alert flooding; those events remain in the audit log and are subject to the existing Layer 3 controls.

Alert acknowledgement is recorded as a separate audit event. Alerts are a review queue; the underlying chained audit events remain the primary record.

## 3. Administrator interface and API

Global administrators with administrator TOTP enabled can open **Settings → Server → Security Audit Logs**.

The console provides:

- Recent audit events, actor/target, result, severity, source, and event details.
- Search across event type, action scope, actor/target usernames, and masked source.
- Severity filtering and pagination.
- Open high/critical alerts and acknowledgement.
- An on-demand audit integrity check with the latest verification result.
- CSV and JSON export, limited to 5,000 events per export.

The API is protected by the existing `admin_user` dependency and therefore rejects non-administrators and administrators who have not completed mandatory TOTP enrollment. Responses containing audit data are marked `Cache-Control: no-store`.

Endpoints:

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/admin/security/audit` | List and filter audit events |
| `GET` | `/api/admin/security/audit/integrity` | Verify chain and checkpoints |
| `GET` | `/api/admin/security/audit/alerts` | List security alerts |
| `POST` | `/api/admin/security/audit/alerts/{alert_id}/acknowledge` | Acknowledge an alert |
| `GET` | `/api/admin/security/audit/export?format=csv` | Export CSV or JSON |
| `GET` | `/api/me/security/activity` | Return security events involving the authenticated user |

The personal activity endpoint is backend-only in this release; a dedicated user-facing activity panel is a later UI enhancement.

## 4. Who controls it?

Event generation, severity assignment, metadata sanitization, chain hashing, integrity verification, and retention are automatic. Mandatory audit logging cannot be disabled from the application interface.

Global administrators can review, filter, verify, acknowledge alerts, and export audit events. There is deliberately no interface for editing or deleting historical audit events, and no API endpoint for such operations.

Administrators should treat audit exports as sensitive records and store them in an access-controlled location.

## 5. Existing-database migration ordering

The Layer 6 audit-event indexes are intentionally created **after** the additive `security_audit_events` migrations in `app/db.py:init_db()`. Older XACIONA databases may already contain that table without newer Layer 6 columns such as `severity`, `correlation_id`, or `event_hash`. Creating an index on one of those columns inside the initial `SCHEMA` script would fail before the migration code could add the column. Keeping these indexes after the column migrations allows both fresh installations and existing databases to initialize safely without deleting or rebuilding historical audit rows.

## 6. Key and database operations

Back up `data/audit.key` together with the corresponding XACIONA database. Restoring one without the other causes the key-binding or chain verification to fail. Do not regenerate `audit.key` to work around an integrity error. Restore the matching key/database backup and investigate the cause.

The runtime `data/` directory is excluded from source control. The audit key must never be committed to Git, copied into a public issue, or included in an application source ZIP.

The audit key is separate from `data/totp.key` and `data/rate_limit.key`. Each key has a different security purpose and all must be protected in backups.

## 7. Known limitations and threat model

- The HMAC chain is **tamper-evident**, not an absolute defense against an attacker who controls the server host, database, application process, and `data/audit.key` at the same time. Independent remote/immutable audit storage would be needed to provide stronger evidence against host-level compromise.
- Events created before Layer 6 are represented by an aggregate signed migration baseline; they cannot be retrospectively assigned per-record hashes from the time they originally occurred.
- The first release has not yet instrumented every application action. In particular, detailed upload/file-validation outcomes and some group/content moderation events are planned for later coverage work.
- Automated alerting is in-application only. External email, SMS, push, SIEM, or remote log forwarding is not included.
- The system records masked network source information and minimal action metadata. It intentionally does not record private chat bodies, media contents, passwords, tokens, or authenticator secrets.
- Audit records and exports can still reveal operational information and should only be accessible to trusted administrators.
- The application test suite is regression evidence, not an independent penetration test or a guarantee that no vulnerabilities remain.

## 8. Verification

Layer 6 regression tests are in `tests/test_14_security_audit.py`. They cover metadata privacy, masked IP addresses, session-token fingerprinting, successful chain verification, record-tampering detection, key-replacement detection, administrator audit APIs, alert acknowledgement, CSV export, retention checkpoints, and non-reuse of event IDs after pruning.

The Layer 6 and related Layers 3–5 focused regression command is:

```sh
pytest -q tests/test_14_security_audit.py tests/test_05_rate_limits.py tests/test_06_admin_2fa.py tests/test_08_host_csrf.py tests/test_09_first_run_setup.py
```
