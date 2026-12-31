# WebSocket resource protection

XACIONA applies the following limits to authenticated WebSocket connections.

| Resource | Limit |
| --- | --- |
| Message sends per user | Burst 10, refilling at 60 per minute |
| Message sends per session | Burst 6, refilling at 40 per minute |
| Incoming events per connection | Burst 120, refilling at 120 per minute |
| Heartbeats per connection | Burst 10, refilling at 10 per minute |
| Concurrent connections | 5 per user, 3 per session |
| Incoming message size | 32 KiB |
| Outbound queue | 100 messages per connection, with a 5-second send timeout |

The database holds the authoritative, HMAC-keyed send budgets across sessions and workers. Frame and heartbeat budgets are local to each connection and do not write rate-limit records. A rejected send is never stored or broadcast. Overloaded connections close with code 1013, excess connections with 1008, and oversized messages with 1009. Binary messages are rejected with 1003.

## Multiple workers

Single-worker deployments use the local connection registry. For multiple workers or replicas, install `requirements-redis.txt`, configure the existing dedicated Redis ACL connection, and set `XACIONA_WS_SHARED_CONNECTIONS=1` on **every** worker. Set `WEB_CONCURRENCY` to the actual worker count when using the supported Compose entry point. All workers for one installation must share the same Redis key prefix, database and rate-limit key. Redis needs `EVAL`, `TIME`, `ZREMRANGEBYSCORE`, `ZCARD`, `ZSCORE`, `ZADD`, `ZREM` and `EXPIRE` for the lease script.

Shared admission fails closed if Redis is unavailable. Leases renew every 20 seconds and expire after 60 seconds if a worker disappears. The existing in-process message and presence broadcasts remain local to each worker, so use a single worker for complete real-time delivery until a cross-worker broadcast mechanism is deployed. Session revalidation continues on each accepted event and during idle periods.

## Verification

`tests/test_websocket_security.py` exercises the local controls and a real WebSocket transport. The CI Redis job tests shared leases against a disposable Redis service. To run the PostgreSQL integration test locally, set `XACIONA_WS_PG_BIN` to the PostgreSQL 18 binary directory and `XACIONA_WS_OPENSSL` to the OpenSSL executable, then run `python -m pytest tests/integration/test_websocket_postgresql.py -q -s`. It creates and removes its own private cluster and never accepts an existing database target.
