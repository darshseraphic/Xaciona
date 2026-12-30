# PG-9.4 Credentials, TLS, Certificates and Retention

## Credential and Windows identity controls (PG-9.4.3)

XACIONA's existing Windows credential module uses CurrentUser DPAPI protection. The PG-9.4.1 wrapper successfully resolved the `xaciona_app` credential as the interactive operator. The PostgreSQL Windows service was classified as `NetworkService`; that is the PostgreSQL service identity, not proof of the XACIONA application process identity.

Before accepting PG-9.4.3, record:

- The actual Windows identity running each XACIONA application worker/service.
- The DPAPI identity that protects the application's credential and evidence that those identities match, or an approved alternative protected-secret design.
- Credential owner, rotation interval, last rotation and next due date.
- Recovery owner, approved recovery procedure and a documented recovery tabletop/drill.
- A runtime authentication test whose evidence records no password, token, DPAPI blob, DSN or connection string.

The phase validator does not rotate credentials or read/decrypt DPAPI blobs. Do not upload or commit `%LOCALAPPDATA%\XACIONA\Secrets`, `*.dpapi`, encrypted key files or credentials. The existing `.gitignore` rules exclude these materials; retain those exclusions.

## Remote TLS policy (PG-9.4.4)

The default proposed baseline in the policy template is TLS 1.2 minimum, with TLS 1.3 permitted. The policy requires certificate-chain validation, hostname validation, rejection of expired certificates, an assigned renewal owner and expiry alerts. If the remote deployment architecture requires stricter controls, the responsible security owner must approve them.

Current staging observation: PostgreSQL reports SSL not configured and the inventory connection does not use TLS. The endpoint is loopback-only (`127.0.0.1`). This is a scoped local staging observation, not evidence of transport security for remote traffic. While remote deployment remains disabled, the operator can approve a documented not-applicable record for the certificate test. Enabling remote deployment requires a real endpoint test that records negotiated TLS version, successful chain and hostname validation, non-expired certificate status, expiry horizon and evidence reference.

Do not enable TLS or replace certificates as part of the offline policy validator. Server configuration, firewall, DNS and certificate deployment changes require a separate change plan and an operator-controlled test.

## Retention and integrity review (PG-9.4.4)

The policy requires separately selected day counts for audit events, security events, durable file payloads and backups. These are organization-specific policy decisions. Obtain approval from the system/data owner and any applicable security, privacy, records-management or legal owner before populating the template. This project does not assert a statutory or contractual retention period.

Document a legal-hold and deletion-exception process, including who can authorize a hold, how it blocks deletion, how it is released, and how each action is audited. Define a recurring audit-chain review and durable-file manifest/integrity review cadence with accountable owners.

Keep PG-6's five unavailable historical file payloads as the already documented exclusion. A retention policy must not silently purge the surviving metadata/references or imply that those five payload bytes were recovered. See `PG-9.3-ACCEPTANCE.md` for the accepted scope boundary.

## Secure policy handling

The policy JSON may contain operational owner references and evidence filenames, but must not contain credentials, secrets, API keys, webhook URLs, private keys, DPAPI blobs, DSNs or connection strings. Generated reports contain summary status and file names, not recipient contact destinations or secret-bearing values. Keep completed policy, evidence and reports in the controlled local operations workspace and apply the organization's access/retention controls to that workspace.
