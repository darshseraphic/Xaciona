# SPECRI internal pre-production security review

Copyright (C) 2026 darshseraphic. Licensed under GNU AGPL-3.0-only; see [`../LICENSE`](../LICENSE).

> **Status: internal review completed; production security certification NOT achieved.** The historical findings in this document record a limited source-code and runtime review of the SPECRI 2.19.1 server baseline, packaged with the v2.19.2 diagnostic/test-kit updates. Current dispositions for v2.20.0 are summarized in the current-status table below. It is not an independent penetration test, certification, compliance audit, or guarantee that the software is secure.

> **Current disposition for v2.20.0:** the original findings below describe the v2.19.1 baseline and are retained as historical review evidence. Windows local HTTPS and the optional LiveKit integration were added in v2.20.0 and partially address the earlier transport/media limitations. These additions have code-level/CI coverage but are not independently certified and have not completed real-device validation.

## Current status after v2.20.0

| Finding | Current disposition | Remaining work |
|---|---|---|
| SEC-001 — application transport | **Mitigated for the Windows launcher path:** the main application uses HTTPS with a host-local CA and leaf certificate. | Each remote device must manually trust the CA after fingerprint verification. The initial certificate portal remains HTTP on a trusted LAN. Non-Windows deployments require manual TLS configuration. No public-internet exposure is supported. |
| SEC-002 — abuse controls | **Open.** Existing throttles remain process-local and incomplete. | Add broader quotas, connection limits and distributed controls; test under adversarial/concurrent load. |
| SEC-003 — single-process state | **Open.** Rooms, participants, sessions and SSE maps remain in memory. | Add shared state and durable persistence only with a tested migration/operations plan. |
| SEC-004 — secure browser context | **Implemented for Windows HTTPS path; physical validation pending.** | Verify certificate enrollment and camera/microphone/screen capture on target Android, iOS and desktop browsers. |
| SEC-005 — file transfer | **Not applicable; feature not implemented.** | Design upload/download security before advertising or shipping file transfer. |
| SEC-006 — production certification | **Not certified.** | Obtain an independent security assessment/penetration test and close findings. |

## Scope

Reviewed components:

- `src/server.js` — HTTP server, authentication, TOTP, authorization, session state, room APIs, SSE, mDNS, static-file serving and shutdown.
- `public/app.js`, `public/index.html`, `public/styles.css` — browser-side flows, dynamic rendering, local tokens, screen/audio/video controls and CSP compatibility.
- `tests/smoke.test.js` — existing automated integration coverage.
- `tools/load-test.js` — synthetic participant/SSE load test.
- Deployment, security and testing documentation.
- `package.json` and `package-lock.json` dependency metadata.

The review did not include a review of an actual public deployment, router firmware, Windows firewall policy on the maintainer's PC, third-party reverse proxy configuration, external TURN/SFU infrastructure, or real participant devices.

## Checks executed in the review environment

| Check | Result | Evidence / limitation |
|---|---|---|
| `npm ci --ignore-scripts` | Passed | No third-party packages installed; npm reported zero vulnerabilities. |
| `npm run check` | Passed | Node syntax checks and bundled QR vendor check passed. |
| `npm test` | Passed | 4 integration tests passed, 0 failed. |
| `npm run audit` | Passed | 0 known npm dependency vulnerabilities at review time; no third-party npm runtime dependencies are declared. |
| HTTP health endpoint | Passed | `/api/health` returned SPECRI status on loopback. |
| Host-interface HTTP health endpoint | Passed | Same process responded on the container's `172.26.39.236:9393` interface. This is a same-host interface test, not an external Wi-Fi client test. |
| Static asset delivery | Passed | Existing integration checks and manual fetch confirmed application assets are served. |
| CodeQL | Not run locally | The repository workflow is configured; GitHub-hosted execution and results require pushing the code and reviewing the Actions/Security tabs. |
| Windows firewall / real phones | Not tested | Requires access to the deployment LAN and physical devices. |
| Independent penetration test | Not performed | Must be commissioned from a qualified independent assessor. |

The review runtime was Node.js 22.16.0, while `package.json` requires Node.js `>=22.21.0`. Functional checks passed, but a supported-runtime validation on Node.js 22.21+ or 24 LTS remains required.

## Positive controls observed

- Administrator passwords are stored as salted scrypt hashes and compared with a timing-safe comparison.
- Administrator session identifiers and participant room tokens are generated with Node's cryptographic random number generator.
- Administrator cookies are `HttpOnly` and `SameSite=Strict`; `Secure` is applied for direct TLS or an explicitly trusted TLS-terminating proxy.
- State-changing requests use Origin / Fetch Metadata checks.
- Failed setup, administrator login, password-reset and password-protected room-join attempts have process-local IP throttling.
- TOTP enrollment is gated by a pending enrollment session and loopback access; replayed TOTP time steps are rejected.
- Recovery codes are high-entropy, stored as hashes, and consumed on use.
- Request bodies, chat messages, notes, signaling frames and retained histories have size/count limits.
- Static path resolution checks that requested files remain under the public directory.
- Browser response headers include CSP, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` and `Cross-Origin-Resource-Policy`.
- Dynamic user-provided values identified in the current frontend template rendering paths are passed through HTML escaping or assigned through `textContent`.
- Room closure requires the room host token; participant endpoints require a room token.
- The current implementation has no file-upload endpoint, so file-upload attack paths are not part of this release's feature set.

## Findings and required actions

### SEC-001 — HTTP transport was not encrypted in the v2.19.1 baseline

- **Severity:** High for use on an untrusted/shared LAN; deployment blocker for internet-facing or sensitive production use.
- **Observation:** The built-in listener uses HTTP and does not issue or manage TLS certificates. Passwords, cookies, TOTP codes and participant room tokens can be observed or modified by a party with a suitable position on the network.
- **Recommendation:** Add a supported HTTPS deployment path (or a documented, locked-down reverse proxy), enable Secure cookies, ensure proxy headers are trusted only from the proxy, and validate SSE streaming through the proxy. Do not port-forward the HTTP listener.
- **Status at v2.19.1 baseline:** Open (historical finding). **Current v2.20.0 disposition:** see the current-status table above; Windows has a built-in local-HTTPS path, while the HTTP onboarding portal and non-Windows manual TLS setup remain limitations.

### SEC-002 — Abuse controls are process-local and incomplete

- **Severity:** Medium.
- **Observation:** Current authentication throttling is in-memory and applies to selected authentication paths. It does not provide distributed protection, and there are no comprehensive per-participant message/signaling quotas or edge-level connection controls.
- **Impact:** A malicious LAN participant may consume CPU/network capacity by generating excessive room events or connections. Process restart clears counters.
- **Recommendation:** Add participant action quotas, per-IP join/connection limits, bounded active-room and SSE-stream controls, and reverse-proxy/network-layer request limits. Re-test legitimate media negotiation after applying limits.
- **Status:** Open; this remains a production hardening task.

### SEC-003 — Single-process, in-memory state

- **Severity:** Medium (availability / operational resilience).
- **Observation:** Rooms, participants, room tokens, event subscriptions and administrator login sessions are process-local. A restart clears them; a second server instance does not share them.
- **Recommendation:** Before institutional deployment, design and test durable/distributed state, graceful draining, restart recovery expectations, monitoring and backup procedures. Do not claim multi-node or high-availability operation today.
- **Status:** Open; architecture roadmap item.

### SEC-004 — Remote-device media required a trusted secure context in the v2.19.1 baseline

- **Severity:** Medium (functionality and transport).
- **Observation:** Modern browsers restrict camera, microphone and screen-capture APIs to secure contexts, with localhost exceptions. A plain HTTP LAN IP is not a reliable remote-device media origin.
- **Recommendation:** Deploy trusted HTTPS for remote media use and validate camera/microphone/display-capture permissions on each target browser/OS.
- **Status at v2.19.1 baseline:** Open (historical finding). **Current v2.20.0 disposition:** the Windows launcher now serves the main app over HTTPS; each remote device still needs verified CA trust, and physical browser media testing remains pending.

### SEC-005 — No file-transfer implementation

- **Severity:** Informational / not applicable to the current feature set.
- **Observation:** There is no upload/download API in this version.
- **Recommendation:** Do not advertise file sharing as implemented. Before adding it, design file-size/type limits, content scanning policy, storage isolation, path safety, authorization, download headers and retention/deletion semantics.
- **Status:** Not applicable to current code; feature remains unimplemented.

### SEC-006 — Production security certification is not evidenced

- **Severity:** Release-governance blocker for any claim of certification.
- **Observation:** Automated smoke tests and this internal review do not constitute a formal security certification.
- **Recommendation:** Define the target assurance standard (if one is required), engage an independent security assessor, provide a deployment threat model and test environment, remediate findings, and retain a signed assessment/report.
- **Status:** Not certified.

## Risk conclusion

No confirmed critical code-execution or authentication-bypass vulnerability was identified during this limited review. This statement is strictly scoped to the files and checks listed above; it must not be interpreted as proof that no such issue exists.

SPECRI remains an early-stage single-host application for controlled evaluation on a trusted private LAN. It is **not approved by this review for public-internet exposure, sensitive institutional use, or a production security certification claim**.

## Retest gates

Before a production claim, at minimum:

1. Complete physical-device verification of the Windows local HTTPS certificate enrollment flow and manually provision trusted TLS for supported non-Windows deployments.
2. Complete a threat model and independent penetration test.
3. Close abuse-control gaps and test them under concurrent load.
4. Validate firewall, client isolation, VLAN routing, numeric-IP access and optional mDNS behavior on representative physical networks.
5. Test supported physical desktop/mobile devices and browsers.
6. Validate the actual target media architecture with end-to-end audio/video/screen-sharing metrics.
7. Run CI and CodeQL on the official GitHub repository and review all alerts.
8. Validate backups, recovery, update/rollback and incident procedures.

## Review provenance

- Reviewed server source baseline: SPECRI 2.19.1 GitHub-preparation archive.
- Diagnostic and load-test additions: SPECRI 2.19.2.
- Review date: 2026-12-25.
- Reviewer type: Internal code-assisted review; not independent.
- Reproduce automated checks with `npm ci`, `npm run check`, `npm test` and `npm run audit` on Node.js 22.21+ or 24 LTS.

## Follow-up: v2.20.0 transport and media changes

The original v2.19.1/v2.19.2 review above is a historical snapshot. The following changes were added in v2.20.0 and have code-level tests, but have **not** been independently penetration-tested:

- Windows launcher now provisions a host-local CA and PFX leaf certificate, trusts the CA for the current Windows user and serves the main application over HTTPS by default.
- A separate HTTP certificate-onboarding portal serves only the public CA certificate. Clients must compare its SHA-256 fingerprint with the host terminal before installing the root. The portal remains a plaintext LAN endpoint and is a deployment risk if exposed to an untrusted network.
- The optional LiveKit integration signs room-scoped JWTs server-side, keeps the API secret in the untracked host `.env`, and proxies WebSocket signaling through the HTTPS origin. The included classroom token policy makes the host the only media publisher; team rooms allow up to 12 publishers.
- The LiveKit integration has automated JWT/signaling-proxy code tests; it has not been tested against a physical LiveKit container on the user's Windows host or target phone network.
- The frontend now retries SSE with backoff and refreshes room state on `visibilitychange`, `pageshow` and `online`. This is not a guarantee against mobile operating-system background suspension.

### Remaining validation blockers

1. Execute certificate install/trust on actual Android and iOS devices and verify secure-context/media APIs.
2. Test camera, microphone and screen share on the target browsers.
3. Test access-point isolation, VLAN routing, Wi-Fi roaming, packet loss, jitter and SSE sleep/wake behavior on the real network.
4. Start the pinned LiveKit server image and verify browser ICE candidate selection, WSS proxying and RTP media packets on the actual Windows/Docker Desktop host.
5. Benchmark increasing viewer counts and publish the hardware/network/media profile. There is no 1,000-participant media certification.
6. Obtain an independent security review/penetration test before making a production-security claim.
