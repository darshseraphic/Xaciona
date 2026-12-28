# Deployment and LAN networking

Copyright (C) 2026 darshseraphic. Licensed under GNU AGPL-3.0-only; see [`../LICENSE`](../LICENSE).

This document describes the Windows single-host deployment, trusted local HTTPS onboarding, optional LiveKit SFU and network boundaries. SPECRI remains an early-stage project; these steps do not constitute production certification.

## Host binding and ports

By default, SPECRI binds to `0.0.0.0` so devices on the reachable LAN can connect. The preferred HTTPS application port is TCP `9393`. If it is occupied, SPECRI can try subsequent application ports through `9404` when automatic fallback is enabled. A separate, minimal HTTP certificate-onboarding portal defaults to TCP `9394` (or the next available port); if both listeners advance, the portal may use TCP `9405`.

- **TCP 9393–9404 (or printed fallback):** HTTPS application, APIs, SSE and WebSocket signaling proxy.
- **TCP 9394–9405 (or printed fallback):** HTTP-only onboarding page and public root certificate download. The exact selected ports are printed at startup. It does not host the application or accept credentials.
- **UDP 5353:** optional mDNS, disabled by default.
- **Optional LiveKit SFU:** TCP 7881 and UDP 50000–60000 for WebRTC media. LiveKit signaling/API port TCP 7880 is accessed locally by the SPECRI reverse proxy and should not be opened to client subnets.

Copy `.env.example` to `.env` only when you need to customize settings. Keep `.env` out of version control. SPECRI stores administrator configuration under the host OS application-data directory by default. Protect the host account and backups.

## Windows local HTTPS setup

`Start.bat` runs `tools/setup-local-tls.ps1` before launching the Node server. The script:

1. Reuses or creates a host-local SPECRI root certificate authority in the current Windows user's personal certificate store.
2. Imports the public root certificate into the current user's Trusted Root Certification Authorities store so the host browser can trust it.
3. Issues a server certificate containing loopback, `specri.local`, the computer name and the private LAN IPv4 addresses detected at startup.
4. Restricts the host data directory ACL to the current Windows user and LocalSystem.
5. Exports only the leaf server certificate and private key as a PFX under the host data directory. The CA private key is non-exportable and is not served by SPECRI.
6. Exports the **public** root certificate for one-time installation on phones and other client devices.

Each remote device must trust the host root certificate once. This is necessary because a private, self-created CA is not in the public browser trust stores. The onboarding portal is plain HTTP so an untrusted device can fetch the public certificate before it can open the HTTPS application. Before installing it, compare the portal's SHA-256 fingerprint with the fingerprint printed in the host terminal. Do not install a certificate whose fingerprint does not match.

### Install on Android

1. Open the certificate onboarding URL printed by SPECRI, for example `http://192.168.1.20:9394/`, while connected to the same trusted Wi-Fi.
2. Download `SPECRI-LAN-Root-CA.cer` and compare its displayed fingerprint with the host terminal.
3. Use Settings → Security/Privacy → Encryption & credentials → Install a certificate → CA certificate. The exact labels vary by Android vendor and version.
4. Reopen the browser and open the HTTPS numeric LAN address, e.g. `https://192.168.1.20:9393/`.
5. Confirm the browser reports a secure connection. Some managed devices or browser policies restrict user-installed roots; test the target device before deployment.

### Install on iPhone/iPad

1. Open the onboarding URL in Safari and download the `.cer` file.
2. Compare the SHA-256 fingerprint with the host terminal before installing.
3. Install the downloaded certificate profile.
4. Open Settings → General → About → Certificate Trust Settings and enable full trust for the SPECRI root certificate.
5. Reopen Safari and visit the numeric HTTPS LAN address.

### Windows/macOS clients

Import the public `.cer` into the current user's Trusted Root Certification Authorities store (Windows) or the System/login keychain and mark it trusted (macOS). Only do this on devices you control.

### Certificate lifecycle

The root CA is retained on the SPECRI host so client devices do not need to repeat trust setup on every server restart. The leaf certificate is refreshed at startup to include the current LAN IP addresses. If the host receives a new IP address, restart SPECRI so the renewed leaf certificate includes it. The root CA can be removed from the Windows trust store when retiring the host; client devices should also remove the old trusted root.

The HTTP onboarding portal serves only the public certificate and static instructions. It must not be exposed to public or untrusted networks. The fingerprint comparison is essential because an HTTP download can be intercepted or replaced by a device on an untrusted network.

## Manual / non-Windows TLS

The supplied PowerShell certificate helper is for Windows 10/11. On macOS/Linux or a custom deployment, provide a server PFX and password file plus a public root certificate using:

```dotenv
SPECRI_TLS_PFX=/absolute/path/to/server.pfx
SPECRI_TLS_PASSWORD_FILE=/absolute/path/to/server-password.txt
SPECRI_TLS_ROOT_CERT_FILE=/absolute/path/to/root-ca.cer
SPECRI_HTTPS=1
```

The certificate must contain SAN entries for every hostname/IP address clients will use, and the issuing root must be trusted by those clients. Do not set `SPECRI_HTTPS=0` except for isolated development/test use; remote camera, microphone and screen-sharing APIs are not available over an ordinary LAN HTTP origin.

## Optional self-hosted LiveKit SFU

The default media fallback is peer-to-peer mesh and is limited to six participants. To use a server-forwarded media plane on the LAN:

1. Install Docker Desktop and enable host networking (Docker Desktop 4.34+ on Windows/macOS; Linux Docker host networking is supported natively).
2. Run `powershell -NoProfile -ExecutionPolicy Bypass -File tools/install-livekit-sfu.ps1`.
3. The installer creates random LiveKit API credentials in the untracked `.env`, writes `deploy/livekit-server.yaml` (also untracked), downloads the browser SDK once into `public/vendor/`, pulls the LiveKit server image and starts the container.
4. Restart SPECRI. It will mint short-lived LiveKit room tokens and proxy the WSS signaling upgrade through the HTTPS application origin.
5. Run `Setup-Firewall.bat` on the host. The optional rules allow TCP 7881 and UDP 50000–60000 from `LocalSubnet` on the Private profile only, in addition to the application/portal TCP ports.

The SDK and image require internet access for the initial installation/download. They are served/run locally afterward; media is not sent to LiveKit Cloud. The installer pins `livekit-client` to `2.26.3` and the Docker image to `livekit-server:v1.14.1`. Review upstream releases and update pins deliberately.

The LiveKit signaling port `7880` should remain host-local; the SPECRI HTTPS server proxies WebSocket upgrades to `127.0.0.1:7880`. Media packets travel over the LAN UDP port range, with TCP 7881 as the optional ICE/TCP path. LiveKit's official port guide describes those listener roles; see [LiveKit ports and firewall](https://docs.livekit.io/transport/self-hosting/ports-firewall/).

The SFU integration is not a 1,000-user capacity guarantee. One room must fit the capacity of its selected SFU node. Benchmark the exact publisher/subscriber mix, video resolution/bitrate, number of screen shares, CPU, memory, packet loss and access-point throughput. For a classroom, prefer a presenter-led model where student cameras and microphones are off unless needed. TURN is not configured by this LAN profile; devices on isolated or routed subnets may need additional network/TURN planning.

To stop the optional SFU without deleting its config, run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/stop-livekit-sfu.ps1
```

## Client isolation, VLANs and Wi-Fi

Same SSID does not guarantee direct client connectivity. Guest Wi-Fi, access-point client isolation, VLAN segmentation, wireless controller policies and endpoint firewalls may block traffic between the host and participants. Permit only the required TCP/UDP ports from the participant subnet to the host. Do not create broad Public-profile firewall rules or router port forwards.

## Local address selection

At startup, SPECRI prints numeric private LAN IPv4 addresses. The dashboard shows a two-step QR flow: first scan the HTTP certificate-onboarding portal, install/trust the certificate, then scan the HTTPS application/join QR. Optional `.local` mDNS advertisement is disabled by default. Multi-homed hosts may have multiple interfaces; choose the address reachable from the participant Wi-Fi. A loopback address such as `127.0.0.1` is only for the host computer.

## Mobile background behavior and SSE

SPECRI uses Server-Sent Events for control-plane updates. Mobile browsers can suspend timers and network streams while a tab is backgrounded or the device sleeps. The frontend reconciles room state, reconnects the event stream and refreshes state when the tab becomes visible or the device returns online. This improves recovery but does not guarantee uninterrupted background operation; verify chat/presence after sleep/wake on each target mobile platform.

## Windows Firewall helper

`Setup-Firewall.bat` creates rules restricted to Private profiles and `LocalSubnet`. It allows TCP app/bootstrap ports `9393–9405` and TCP `7881`, plus UDP `50000–60000` for the optional SFU. It does not open public profiles or router ports. Use `Remove-Firewall.bat` to remove the rules. If custom ports are configured, adjust the rules explicitly.

## Exposure warning

Do not port-forward the application or certificate portal to the public internet. The certificate onboarding endpoint is intentionally HTTP and relies on fingerprint comparison to defend against substitution. Read [`../SECURITY.md`](../SECURITY.md) before deployment beyond a trusted private LAN.

## Capacity and topology

One SPECRI process owns the room/control-plane state. Redis and PostgreSQL are not integrated. Optional LiveKit provides SFU media forwarding, but the Node control plane remains single-process and every room must fit the capacity of one SFU node. Synthetic control-plane tests do not verify real phone Wi-Fi, SSE background recovery or media capacity.
