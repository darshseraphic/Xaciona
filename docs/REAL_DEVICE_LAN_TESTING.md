# SPECRI real-device LAN and media validation

Copyright (C) 2026 darshseraphic. Licensed under GNU AGPL-3.0-only; see [`../LICENSE`](../LICENSE).

> **Execution status: not yet physically verified.** This guide and the field-test tools make the checks repeatable and collect evidence. They do not mark a test passed until it is performed on the target phones, computers, Wi-Fi access point and media configuration.

## Test matrix

Use `https://<HOST-LAN-IP>:9393/field-test.html` from each client after installing and trusting the SPECRI root CA. Run `tools/diagnose-lan.ps1` on the Windows host. For SFU mode, also run `tools/check-livekit-readiness.ps1`.

| Test | Test method | Evidence needed | Status |
|---|---|---|---|
| Android Chrome certificate installation | Install downloaded CA, verify SHA-256 out-of-band, enable user CA trust as device requires, reopen Chrome | Host fingerprint, device/Android/Chrome versions, no TLS warning, `isSecureContext=true` | Pending physical run |
| iOS Safari certificate installation | Install profile, explicitly enable full trust under Certificate Trust Settings, reopen Safari | Host fingerprint, iOS/Safari versions, no TLS warning, `isSecureContext=true` | Pending physical run |
| Remote HTTPS access | Open numeric host LAN IP from a separate device, then `/api/health` and this page | Device, host IP/subnet (redact before sharing), HTTP health success, TLS result | Pending physical run |
| Camera and microphone | Tap the user-gesture test; grant permissions; verify preview and mic input; stop tracks | Track start state, device/browser, permission result | Pending physical run |
| Screen sharing | Tap screen-share test and choose an available surface; stop from browser UI | API availability and successful `getDisplayMedia`; mark unsupported where browser/device does not offer it | Pending / browser-dependent |
| QR-based room joining | Scan the host's room QR using the phone camera and complete join | Room code redacted/partial, final `/join/CODE` origin, successful room join | Pending physical run |
| Chat and participant synchronization | Join from two clients; send messages both directions; join/leave a third client | Matching chat, participant counts and reactions/notes | Pending physical run |
| Mobile sleep/wake recovery | Background/lock 1–5 minutes; send an event from another client; resume and inspect room state | Recovery time, visibility/online lifecycle events, missed or recovered state | Pending physical run |
| Wi-Fi roaming | Move between APs or toggle Wi-Fi while in a room | SSID/AP arrangement, interruption length, reconnection time, room continuity | Pending physical run |
| P2P media (2–6 participants) | Disable SFU; test audio/video/screen-share with 2, then 4, then max 6 real clients | Browser peer connection state, `getStats()` samples, CPU and observed quality | Pending physical run |
| LiveKit SFU (8+ participants) | Enable SFU; confirm container; join at least 8 distinct browser clients; publish from an authorized presenter | Container version/state, participant count, receive tracks, CPU/RAM/NIC, reconnect results | Pending physical run |
| AP/client isolation | Compare normal private SSID, guest SSID, isolation on/off and VLANs where available | Router/AP settings and whether clients can reach host and each other | Pending network run |
| Network jitter and packet loss | Capture active WebRTC `getStats()` / LiveKit diagnostics during media; include a controlled impairment run if possible | RTP packet loss counters, jitter, RTT, bitrate, frame rate, glass-to-glass latency | Pending media run |

## 1. Prepare the host

1. Use a disposable test room and a private/trusted LAN. Do not port-forward SPECRI ports.
2. Use Node.js 22.21+ or 24 LTS.
3. Start SPECRI with `Start.bat`; record the actual HTTPS app URL, HTTP certificate portal URL and SHA-256 root-certificate fingerprint printed by the host.
4. Run `powershell -NoProfile -ExecutionPolicy Bypass -File tools/diagnose-lan.ps1` from the repository root. The script is read-only and writes a JSON report. Review it before sharing; it includes host and network metadata.
5. If the Windows firewall needs a rule, use the documented Private-profile helper, then repeat the test. Do not expose the application on a Public profile.
6. Use a numeric private LAN IPv4 address, not `specri.local`, for the baseline test.

## 2. Install and verify the CA on phones

1. Connect the phone to the same trusted Wi-Fi as the host and temporarily disable mobile data to isolate the Wi-Fi path.
2. Open the certificate portal shown by the host, usually `http://<HOST-LAN-IP>:9394/`.
3. Download the public root certificate. Compare its SHA-256 fingerprint with the host terminal over a trusted channel. Do not install it when the fingerprints differ.
4. Android: install the CA certificate using the Android Security / Encryption & credentials UI. Exact menus vary by vendor and Android release; some apps do not trust user-installed CAs.
5. iOS/iPadOS: install the downloaded configuration profile, then enable full trust in Settings → General → About → Certificate Trust Settings.
6. Close and reopen the browser. Visit `https://<HOST-LAN-IP>:9393/field-test.html`. A successful load with no certificate warning and `window.isSecureContext=true` is the device-side HTTPS pass condition.
7. The page cannot inspect the phone's certificate store. It can only report that this browser successfully loaded the HTTPS origin.

## 3. Run the interactive field-test page

On every client, open `/field-test.html` and:

1. Confirm host health and HTTPS status.
2. Tap **Test camera + microphone**, grant permission, confirm the preview and microphone activity, then tap **Stop media tracks**.
3. Tap **Test screen sharing**. Choose a surface if prompted. Some mobile browsers do not expose screen capture; record `Not applicable` rather than treating unsupported API presence as a product bug.
4. Run the 25-request HTTP sample. This reports HTTP request success/failure and round-trip-time percentiles. It is not IP packet loss or RTP jitter.
5. Enter the room code to open the real participant join route, and separately scan the actual room QR code to test the camera-to-join path.
6. Leave the lifecycle monitor open during lock/background, Wi-Fi toggle and roaming exercises.
7. Set each manual test to Pass, Fail or Not applicable and download the JSON report. Inspect the report and redact private IPs, device labels and network names before sending it to anyone.

## 4. Verify room collaboration on two or more devices

1. Create a disposable room on the host.
2. Join it from at least one separate device using the QR or six-character code.
3. Verify the participant count on both devices.
4. Send chat messages in both directions; test reactions, notes and screen markers.
5. Join a second client, then leave from one client. Confirm the participant list and count converge.
6. Lock/background the phone for 1–5 minutes. Send a message from another participant, resume the phone and verify that room state and the live event connection recover.
7. Repeat while toggling Wi-Fi, moving between access points, and on guest Wi-Fi if relevant. Record each condition separately.

## 5. Validate P2P and SFU media

### P2P fallback

1. Disable LiveKit on a disposable instance and restart SPECRI.
2. Test 2 participants first, then 4, then up to the documented 6-participant limit.
3. Verify audio, camera and screen-sharing tracks, connection state, audio playback, re-negotiation and recovery after a brief network interruption.
4. For actual media quality, inspect `RTCPeerConnection.getStats()` from the browser's WebRTC diagnostics or developer tools. Record inbound/outbound RTP packets, bytes, frames, packets lost, jitter and candidate-pair RTT where exposed.

### LiveKit SFU

1. Install and configure the optional LiveKit service per `docs/DEPLOYMENT.md`.
2. Run `powershell -NoProfile -ExecutionPolicy Bypass -File tools/check-livekit-readiness.ps1`. This checks local service/container readiness only; it does not prove that media is flowing.
3. Confirm the app's `/api/bootstrap` identifies the SFU mode and the `specri-livekit` container is running.
4. Confirm LAN media ports/ICE paths are permitted on the private network. TCP checks alone cannot prove UDP media reachability.
5. Join with at least eight distinct real browser clients. In a classroom room, keep viewer mic/camera publishing off and have the presenter publish screen/audio as intended by the room policy.
6. Confirm viewers receive actual forwarded media. Increase gradually (8, 20, 30, 50) and stop when quality objectives are missed. Record server CPU, memory, NIC traffic, packet loss, jitter, RTT, bitrate, frame rate and reconnect behaviour.
7. Do not infer 1,000-viewer capacity from 8 participants, synthetic SSE tests or the room admission limit.

## 6. Network isolation and impairment

Test the same topology under: standard private SSID; guest SSID; AP/client isolation enabled and disabled; VLAN separation if used; Windows firewall Private profile; VPN active/inactive; and AP roaming if multiple APs exist. Record whether client-to-host and client-to-client paths work. Numeric IP addresses remove DNS from the equation but do not bypass routing, firewall or AP isolation.

For controlled jitter/packet-loss tests, use a dedicated test network and an approved network impairment tool/router feature. Do not introduce impairment on a shared production or household network. Capture RTP/LiveKit statistics while the media call is active. The field page's HTTP RTT variation must not be labelled as RTP jitter.

## 7. Results and evidence hygiene

Keep one JSON field-test report per device, plus the host and SFU readiness reports. Record the SPECRI commit, Node.js version, OS/browser versions, device models, AP/router make/model/firmware, SSID class (private/guest), subnet/VLAN, LiveKit version, participant count and timestamps.

Never commit `.env`, private keys, PFX files, TOTP secrets, recovery codes, administrator configuration, room tokens, cookies, public IPs or participant personal data. Redact LAN IP addresses and network labels before sharing reports publicly.

## Interpretation

A test is only **Pass** after the described real action succeeds. A diagnostic page load, a host-side socket check, a CI test or a synthetic control-plane load test is supporting evidence—not proof of the physical-device test. Mark browser features as **Not applicable** only where the browser/device genuinely does not support that capability, and state the browser version.
