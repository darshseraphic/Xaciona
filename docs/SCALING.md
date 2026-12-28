# SPECRI scaling and media architecture

Copyright (C) 2026 darshseraphic. Licensed under GNU AGPL-3.0-only; see [`../LICENSE`](../LICENSE).

This document distinguishes the optional single-node LiveKit SFU integration from the future distributed control-plane architecture. Neither the configured room admission limit nor a synthetic SSE test is a real-device or media capacity guarantee.

## Current architecture

- **Control plane:** one SPECRI Node.js process, in-memory room/session maps and SSE event streams. It handles room admission, participant presence, chat, reactions, shared notes, markers and session lifecycle.
- **Small-room media fallback:** browser WebRTC peer-to-peer mesh, intentionally limited to six participants.
- **Optional SFU media:** self-hosted LiveKit, installed with `tools/install-livekit-sfu.ps1`. SPECRI signs a room-scoped LiveKit JWT, serves the local `livekit-client` UMD bundle and proxies WSS signaling through its HTTPS server. LiveKit forwards WebRTC audio/video/screen tracks.
- **Transport:** the Windows launcher prepares local HTTPS. Each remote device must install and trust the SPECRI root CA once. Media packets use the LAN's UDP/TCP ICE path; the local deployment profile does not configure TURN.

## Optional LiveKit deployment

The installer pins `livekit-client@2.26.3` and `livekit-server:v1.14.1`. It downloads the SDK and image during setup; after that, both are served/run locally and runtime media does not depend on an external cloud provider.

The sample LiveKit configuration uses:

- Signaling/API listener: TCP `7880`, host-local and reached through the SPECRI WebSocket proxy.
- ICE/TCP fallback: TCP `7881`.
- ICE/UDP range: UDP `50000–60000`.
- `use_external_ip: false` for a direct local-LAN deployment.
- A locally generated API key/secret stored in the untracked `.env` and `deploy/livekit-server.yaml` files.

Docker host networking is used so LiveKit can advertise the host's physical LAN interfaces. Docker Desktop 4.34+ requires host networking to be enabled in its settings on Windows/macOS. Linux supports host networking directly. Verify the LiveKit container logs and inspect actual ICE candidates on every target network.

The installer does not configure TURN. Same-subnet participants may connect directly over LAN UDP, but VLAN routing, AP isolation, corporate firewall rules or UDP-blocking networks can require TURN or additional networking work. Do not open the full media port range to public networks.

## One-room capacity boundary

LiveKit is an SFU, not a magic unlimited broadcaster. A LiveKit room is hosted by one media node. Additional nodes can serve additional rooms, but do not automatically split a single room across multiple nodes. See the [LiveKit deployment documentation](https://docs.livekit.io/transport/self-hosting/deployment/) and [ports/firewall reference](https://docs.livekit.io/transport/self-hosting/ports-firewall/).

SPECRI does not currently publish a measured participant capacity for the optional SFU. It must be benchmarked on the exact target host, switch, Wi-Fi APs and client devices. Measure at least:

- Number of connected viewers and active publishers.
- Number of simultaneous screen shares and video tracks.
- Resolution, frame rate, bitrate and codec.
- Host CPU, memory, NIC throughput, packet rate and event-loop delay.
- Wi-Fi airtime utilization, packet loss, jitter and end-to-end glass-to-glass latency.
- Client reconnect behaviour after sleep/wake, Wi-Fi roaming and brief network loss.
- Browser/device mix and supported media APIs.

For a large classroom, start with a presenter-led broadcast model:

1. The teacher/presenter publishes one screen share and optional microphone audio.
2. Participants subscribe to the presenter's track.
3. Participant microphones and cameras stay off by default.
4. Chat, reactions, notes and questions use the SPECRI control plane.
5. Breakout rooms are separate rooms with deliberately smaller admission limits.

## Future distributed control plane

```text
Browsers (many rooms / large deployments)
             |
          HTTPS/WSS
             |
    LAN reverse proxy / gateway
             |
      SPECRI API replicas
             |
      Redis (presence / pub-sub)
             |
    PostgreSQL (durable metadata)

Separate per-room media plane:
Browsers <---- WebRTC ----> LiveKit SFU node
```

- **Redis:** shared presence, pub/sub, room event distribution and distributed rate limits before running multiple SPECRI API processes.
- **PostgreSQL:** durable institution configuration, account/role records, policy and audit metadata if a deployment needs persistence.
- **Media authorization:** more granular teacher/participant permissions, presenter-only publishing and room lifecycle enforcement against the SFU.
- **TURN:** evaluate embedded LiveKit TURN/TLS or a dedicated TURN service for networks that cannot establish direct LAN ICE paths.
- **Observability:** record resource usage and media quality without logging tokens, room secrets or private content.

## Current vs. target

| Capability | Current implementation | Target |
|---|---|---|
| Room/control plane | One Node process, in-memory | Multiple API replicas + Redis |
| Persistent institution data | Not implemented | PostgreSQL |
| Tiny room media | P2P mesh, up to 6 | SFU |
| Larger room media | Optional self-hosted LiveKit single-node SFU | Measured/managed SFU nodes and admission policy |
| 1,000-viewer broadcast | Not benchmarked or certified | Physical and media benchmark with a stated hardware profile |
| Remote HTTPS on Windows | Local CA + one-time client trust | Managed internal PKI or trusted certificate distribution |
| Physical LAN/mobile validation | Pending | Repeatable Android/iOS/desktop test matrix |

**Do not claim 1,000+ real media users until an end-to-end benchmark has completed on representative hardware and the results (including network topology and media settings) are published.**
