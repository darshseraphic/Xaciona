# Security Policy

XACIONA handles account credentials, sessions, authenticator factors and recovery codes, messages, uploaded files, and server administration. Security reports are welcome and should be sent privately so that vulnerabilities can be investigated without putting users or deployments at unnecessary risk.

## 1. Reporting a vulnerability

**Do not report suspected vulnerabilities in public GitHub issues, public pull requests, social media posts, or other public channels before coordinating disclosure.**

Send a private report to:

**Darshseraphic (Darshan)**  
[Darsh.seraphic@gmail.com](mailto:Darsh.seraphic@gmail.com)

Use a subject such as:

`XACIONA Security Report: <short summary>`

Please include, where possible:

- The affected XACIONA version, commit, or release.
- The affected component, endpoint, or feature.
- A concise description of the vulnerability and its potential impact.
- Reproduction steps that use a test account and a system You own or are authorized to test.
- Relevant sanitized logs, request/response examples, screenshots, or proof-of-concept code.
- Any suggested mitigation or fix.

Do not include real user passwords, session cookies, authentication tokens, TOTP seeds, private keys, private messages, or other users' personal data in a report. Redact secrets and identifying information.

## 2. Coordinated disclosure

Please allow the maintainer a reasonable opportunity to validate the report, assess impact, prepare a fix or mitigation, and coordinate an advisory before publicly disclosing technical details. Do not publish exploit code or details that would enable attacks while the issue remains unresolved.

The maintainer will make reasonable efforts to acknowledge and investigate reports, but this project does not currently promise a response deadline, service-level agreement, or vulnerability bounty. Please do not assume a report has been received until the maintainer confirms it.

If a report is not accepted as a vulnerability, the maintainer may explain the decision and, where practical, suggest a safer configuration or alternative mitigation.

## 3. Authorized testing and researcher conduct

Only test systems that You own or for which You have explicit authorization. The public availability of the XACIONA source code does not authorize testing someone else's live server, accounts, network, or data.

When conducting good-faith research on an authorized installation:

- Use test accounts and non-production data wherever possible.
- Avoid accessing, modifying, deleting, or retaining data belonging to other users.
- Do not disrupt service, exhaust storage or resources, or perform destructive testing.
- Do not use social engineering, phishing, credential theft, malware, or denial-of-service techniques.
- Stop testing and report promptly if You encounter data or access beyond the authorized scope.
- Securely delete any test data or evidence that contains sensitive information when it is no longer needed for verification.

This policy does not grant permission to access systems or data that You do not own or have explicit authorization to test, and it does not override applicable law or third-party terms.

## 4. Scope

This policy applies to the official XACIONA source repository and software distributed by the project maintainer. Reports may concern, for example:

- Authentication, password handling, sessions, two-factor authentication, and persistent brute-force/rate-limit protection.
- WebSocket authorization and session revocation.
- Account creation, permissions, administrator functions, and account deletion.
- Message confidentiality, access control, moderation, and attachment handling.
- File uploads, downloads, storage quotas, and path handling.
- Cross-origin protections, request validation, and security headers.
- Sensitive information exposure or security-relevant configuration errors.

Third-party dependencies should be reported to their respective maintainers as appropriate. A weakness in an upstream dependency may also be reported to the XACIONA maintainer when it materially affects XACIONA.

## 5. Persistent rate limiting and brute-force protection

The current implementation uses a backend-integrated, SQLite-backed rate limiter. Request budgets and failed-verification cooldowns survive application restarts. First-run administrator setup, password, TOTP, signup, join-request, sensitive account (including individual session revocation), selected administrative, and upload-initialization operations are covered. Signup request bodies are counted while streaming and capped at 42 MiB even when `Content-Length` is absent. Rate-limited responses use HTTP 429 and a `Retry-After` header; oversized signup bodies receive HTTP 413.

Limiter identifiers use HMAC-SHA-256 with the separate server-local `data/rate_limit.key`. Security events contain masked source hints and pseudonymous fingerprints; they do not store passwords, TOTP codes, cookies, raw session tokens, or full IP addresses. Event records are retained for 30 days and stale buckets for 7 days. Global administrators can review aggregate activity in **Settings → Server → Security & Rate Limits**. The initial dashboard is read-only and policy defaults are fixed in the backend.

Back up `data/rate_limit.key` together with `data/officechat.db`. XACIONA checks a keyed integrity marker and fails startup if the key is missing or replaced; restore the key and database from the same backup generation. On POSIX systems the application attempts to set mode `0600`. On Windows, protect the data directory with restrictive NTFS permissions. Never commit the key to source control or include it in a public support report.

By default, XACIONA trusts the direct network peer and ignores forwarded client-address headers. When operating behind a reverse proxy, set `XACIONA_TRUSTED_PROXY_CIDRS` to the exact proxy IPs/CIDRs you control. Do not trust arbitrary `X-Forwarded-For` values. Application-level rate limiting is not DDoS protection; public deployments also need suitable proxy/firewall limits and upstream network protection. See [rate-limit controls](#5-persistent-rate-limiting-and-brute-force-protection) for thresholds, cooldown behavior, configuration, and operational limitations.

## 6. Mandatory administrator 2FA and sensitive actions

Every global server administrator must enroll authenticator-app TOTP before accessing normal server features. An administrator without a complete encrypted TOTP enrollment is restricted to the enrollment and logout flow; protected HTTP APIs reject the account and WebSocket connections are denied or closed. Global administrators cannot disable TOTP while retaining the global administrator role. A target account must enable TOTP before it can be promoted to global administrator. Group-level administrator roles do not independently trigger this global requirement.

TOTP enrollment requires the current account password and a fresh six-digit code. Enabling TOTP generates twelve 128-bit one-time recovery codes. The server stores only their hashes; each code can be used once at login or, where allowed, step-up verification. Personal password changes require a fresh TOTP code (not a recovery-code substitute); account deletion requires both a fresh TOTP code and one unused recovery code. The plaintext list is returned once and must be stored securely by the account owner. Regeneration requires password and a fresh authenticator code; an existing recovery code cannot authorize regeneration.

High-impact personal account changes and global-administrator mutations require a short-lived, one-use verification grant. The user confirms the current password and the factors required by the specific operation. Password changes require TOTP (not a recovery-code substitute); account deletion requires both TOTP and one unused recovery code. Other eligible step-up actions may accept a TOTP or recovery code according to their policy. A grant is bound to the user, exact session, exact action/target, and a two-minute expiry. Only the grant hash is stored. Never log or disclose passwords, TOTP values, recovery-code plaintext, authenticator seeds, session cookies, or raw grants.

If a global administrator loses both their authenticator and all unused recovery codes, there is no remote reset endpoint. An operator with direct filesystem/database access must stop XACIONA, back up `data/officechat.db`, `data/totp.key`, and `data/rate_limit.key`, and run the interactive local helper from the project root:

```sh
python tools/recover_admin_2fa.py --username <username>
```

The helper requires the exact confirmation phrase, clears only that administrator's TOTP material, recovery codes, sessions, login challenges, and step-up grants, and writes a local audit event. It preserves the administrator role and account content; after restarting, the account is restricted to password login and mandatory TOTP re-enrollment. Do not make this script or its underlying operation available over HTTP. See [administrator authentication controls](#6-mandatory-administrator-2fa-and-sensitive-actions) for the complete lifecycle, action scopes, recovery procedure, backup notes, and limitations.

## 7. Host, origin, CSRF, and first-run protections

XACIONA validates the HTTP `Host` header against `XACIONA_ALLOWED_HOSTS` before routing. The default list covers `localhost`, loopback addresses, and `xaciona.local`; the standard launcher adds its detected LAN IP before importing the application. Direct ASGI/container deployments must configure their public hostnames explicitly. Unknown or duplicate Host headers are rejected. XACIONA does not use `X-Forwarded-Host` to expand the allowlist.

Unsafe HTTP methods (`POST`, `PUT`, `PATCH`, and `DELETE`) require a same-origin `Origin` or, when Origin is absent, a same-origin `Referer`. Authenticated state-changing requests also require the session-bound `oc_csrf` cookie and a matching `X-Xaciona-CSRF` header. The database stores only the CSRF token hash in the session row. The authentication cookie remains HttpOnly; the CSRF cookie is readable by same-origin JavaScript and uses SameSite Strict, with Secure enabled for HTTPS. Password changes and session rotations rotate the CSRF value. Logout and session/account revocation invalidate the associated session row. WebSocket handshakes require an approved Host, a same-origin Origin header, a valid session, and the matching CSRF cookie.

The normal first administrator is created from the server terminal by `python run.py`. The optional API bootstrap endpoint is disabled unless an operator sets `XACIONA_SETUP_TOKEN` to at least 32 bytes of high-entropy secret material. It is loopback-only by default; remote API setup additionally requires `XACIONA_SETUP_ALLOW_REMOTE=true`. Remove the setup secret and disable remote setup immediately after successful bootstrap. The database stores a one-way `bootstrap_completed` marker so the endpoint does not reopen if users are later deleted.

Configure exact hostnames and proxy peers before deployment. `XACIONA_ALLOWED_HOSTS` accepts comma-separated hostnames/IP addresses without schemes or ports. `XACIONA_TRUSTED_PROXY_CIDRS` must contain only proxy addresses/CIDRs under your control; the proxy must overwrite forwarded scheme/client headers and preserve the original Host. See [request security controls](#7-host-origin-csrf-and-first-run-protections) for the CSRF lifecycle, legacy-session migration, setup-token operation, request-validation order, and reverse-proxy guidance.


### Audit integrity

Security Layer 6 records sensitive security activity in a central audit trail and provides HMAC-SHA-256 integrity chaining for new records. Keep `data/audit.key` protected and back it up together with the exact database snapshot it authenticates. Do not regenerate the key if it is missing or an integrity check fails; restore the matching key/database backup and investigate. Audit records are privacy-filtered and do not store passwords, authenticator codes, recovery-code plaintext, session tokens, CSRF tokens, private message contents, or uploaded file contents. The local hash chain is tamper-evident but does not independently protect against an attacker who controls both the host and the audit key. See [audit integrity controls](#audit-integrity).

## 8. Supported versions

Unless the maintainer states otherwise in a release or security advisory, security fixes are developed for the latest version available in the official XACIONA repository. Older copies, personal forks, modified builds, and deployments with local patches may not receive fixes from the project.

Keep the server and its dependencies updated. Restrict network access, use trusted HTTPS certificates for real deployments, protect the server's data directory and secrets, and maintain tested backups.

## 9. Security limitations

XACIONA is not currently an end-to-end encrypted messenger. The server can access message contents and ordinary uploaded files. Those contents are not application-encrypted at rest by the current implementation. A vulnerability report should take this architecture into account when describing confidentiality impact.

The project source and documentation describe implemented controls and known limitations, but they are not a guarantee that the software is free of vulnerabilities. Deployers remain responsible for securing the host, network, TLS configuration, backups, operating system, and access to the server.

## 10. Contact

For security reports and coordination:

**Darshseraphic (Darshan)**  
[Darsh.seraphic@gmail.com](mailto:Darsh.seraphic@gmail.com)
