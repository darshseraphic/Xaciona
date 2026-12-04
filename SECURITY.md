# Security Policy

XACIONA handles account credentials, sessions, messages, uploaded files, and server administration. Security reports are welcome and should be sent privately so that vulnerabilities can be investigated without putting users or deployments at unnecessary risk.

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

- Authentication, password handling, sessions, and two-factor authentication.
- WebSocket authorization and session revocation.
- Account creation, permissions, administrator functions, and account deletion.
- Message confidentiality, access control, moderation, and attachment handling.
- File uploads, downloads, storage quotas, and path handling.
- Cross-origin protections, request validation, and security headers.
- Sensitive information exposure or security-relevant configuration errors.

Third-party dependencies should be reported to their respective maintainers as appropriate. A weakness in an upstream dependency may also be reported to the XACIONA maintainer when it materially affects XACIONA.

## 5. Supported versions

Unless the maintainer states otherwise in a release or security advisory, security fixes are developed for the latest version available in the official XACIONA repository. Older copies, personal forks, modified builds, and deployments with local patches may not receive fixes from the project.

Keep the server and its dependencies updated. Restrict network access, use trusted HTTPS certificates for real deployments, protect the server's data directory and secrets, and maintain tested backups.

## 6. Security limitations

XACIONA is not currently an end-to-end encrypted messenger. The server can access message contents and ordinary uploaded files. Those contents are not application-encrypted at rest by the current implementation. A vulnerability report should take this architecture into account when describing confidentiality impact.

The project source and documentation describe implemented controls and known limitations, but they are not a guarantee that the software is free of vulnerabilities. Deployers remain responsible for securing the host, network, TLS configuration, backups, operating system, and access to the server.

## 7. Contact

For security reports and coordination:

**Darshseraphic (Darshan)**  
[Darsh.seraphic@gmail.com](mailto:Darsh.seraphic@gmail.com)
