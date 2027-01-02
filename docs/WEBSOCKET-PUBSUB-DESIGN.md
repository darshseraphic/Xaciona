# Cross-worker WebSocket delivery design

The current hub keeps sockets, sender queues and presence in each process.
Worker-local events are `message` (WebSocket sends, uploads and forwards),
`message_refresh` (edits/deletes, pins, polls and membership changes),
`groups_changed`, `members_changed`, `users_changed`, `join_request` and
`join_requests_changed`. Presence snapshots, session and user kicks, and
shutdown/slow-client disconnects are also local. `pong`, errors, handshake
rejections and individual transport closes stay local by design. The server
monitor currently reports local socket counts.

## Proposed behavior

An opt-in Redis Pub/Sub channel carries event kinds and identifiers only.
Workers ignore their own publications and deduplicate event IDs. The existing
post-commit notification sites publish alongside local handling. Receivers resolve
messages and current membership from the database, validate each socket's
session and account, and apply the existing privacy and direct-message block
rules before enqueueing. Other notifications carry identifiers for a fresh
client-side fetch. Administrator notifications require a current administrator.
Revocation invalidations close matching local sockets on every worker.

Shared admission remains responsible for connection limits. Presence uses
expiring, renewed Redis connection leases and periodic reconciliation so a
crashed worker eventually disappears. Each worker computes visibility for its
own viewers. Redis outages are logged without credentials, and committed writes
continue; subscribers reconnect with bounded backoff. Pub/Sub is transient, so
clients refresh their active history and group list on reconnect and periodically
while connected to recover missed notifications. Presence is refreshed after
reconnection and lease expiry.

The feature is disabled by default. See [WebSocket security](WEBSOCKET-SECURITY.md)
for configuration and verification. Existing limits and the single-worker
deployment recommendation remain unchanged. No PostgreSQL gate status changes
are part of this work.
