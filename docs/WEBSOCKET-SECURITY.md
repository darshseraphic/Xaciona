# WebSocket resource protection

XACIONA applies the following limits to authenticated WebSocket connections.

| Resource | Limit |
| --- | --- |
| Message sends per user | Burst 10, refilling at 60 per minute |
| Message sends per session | Burst 6, refilling at 40 per minute |
| Incoming events per connection | Burst 20, refilling at 120 per minute |
| Heartbeats per connection | Burst 2, refilling at 10 per minute |
| Concurrent connections | 5 per user, 3 per session |
| Incoming message size | 32 KiB |
| Outbound queue | 100 queued messages; 4 MiB of UTF-8 payload per connection including the in-flight send |
| Outbound send timeout | 5 seconds by default, configurable with `XACIONA_WS_SEND_TIMEOUT_SECONDS` (0.1–30) |

The database holds the authoritative, HMAC-keyed send budgets across sessions and workers. Frame and heartbeat budgets are local to each connection and do not write rate-limit records. A rejected send is never stored or broadcast. Excess connections are rejected before upgrade with a 1008 policy close, which an HTTP client may see as a 403 handshake rejection. Established overloaded connections close with 1013, oversized messages with 1009 and binary messages with 1003. Chat bodies retain the separate 4,000-character limit.

Each socket has one FIFO sender. A full queue, exceeded byte budget or failed/timed-out send disconnects only that socket. On reconnect the browser reloads the active conversation's latest history and can load earlier pages. The byte budget measures serialized payload bytes, not total Python or transport memory.

## Multiple workers

Single-worker deployments use the local connection registry. For multiple workers or replicas, install `requirements-redis.txt` (included in the container image), configure `XACIONA_REDIS_ENABLED=1` and the dedicated `XACIONA_REDIS_URL` ACL connection, and set `XACIONA_WS_SHARED_CONNECTIONS=1` on **every** worker. Set `WEB_CONCURRENCY` to the actual worker count. Compose passes these settings to the application. Supply Redis through an approved private network with TLS and a dedicated ACL user; the default Compose network is internal, so an external Redis deployment needs a reviewed network override. Keep the URL in protected configuration and out of Git and logs.

All workers for one installation must share the same Redis key prefix, database and rate-limit key. Redis needs `EVAL`, `TIME`, `ZREMRANGEBYSCORE`, `ZCARD`, `ZSCORE`, `ZADD`, `ZREM` and `EXPIRE` for the lease script, plus commands required by the enabled authentication cache.

Shared admission fails closed if Redis is unavailable. Leases renew every 20 seconds and expire after 60 seconds if a worker disappears. The existing in-process message and presence broadcasts remain local to each worker, so use a single worker for complete real-time delivery until a cross-worker broadcast mechanism is deployed. Session revalidation continues on each accepted event and during idle periods.

## Verification

`tests/test_websocket_security.py` exercises the local controls and a real WebSocket transport. The CI Redis job tests shared leases against a disposable Redis service. To run the PostgreSQL integration test locally, set `XACIONA_WS_PG_BIN` to the PostgreSQL 18 binary directory and `XACIONA_WS_OPENSSL` to the OpenSSL executable, then run `python -m pytest tests/integration/test_websocket_postgresql.py -q -s`. It creates and removes its own private cluster and never accepts an existing database target.
