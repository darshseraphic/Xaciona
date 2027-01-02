# WebSocket Security – COMPLETED – ENGINEERING: Resource Protection

**Status** **COMPLETED – ENGINEERING** for the controls described below.
The recorded quiet-workload latency exceeded the initial overhead target. See the verification
results below before selecting a production topology.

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

Shared admission fails closed if Redis is unavailable. Leases renew every 20 seconds and expire after 60 seconds if a worker disappears. Session revalidation continues on each accepted event and during idle periods.

### Optional cross-worker delivery

`XACIONA_WS_PUBSUB=1` enables Redis Pub/Sub delivery. It defaults to `0` and
requires `XACIONA_WS_SHARED_CONNECTIONS=1` and the Redis settings above on
every worker. The dedicated Redis ACL also needs `PUBLISH`, `SUBSCRIBE`,
`UNSUBSCRIBE`, `SADD`, `SMEMBERS`, `DEL` and `ZRANGEBYSCORE`, access to
the `<prefix>:ws:events:v1` channel and `<prefix>:{ws-presence}:*` keys.
Use the same database, Redis prefix and rate-limit key across workers.

Events contain identifiers only. Each worker checks current sessions and
membership and reloads message data with viewer-specific privacy rules.
Revocations close matching sockets; presence uses renewed 45-second Redis
entries and a 10-second reconciliation cycle. A crashed worker's presence
expires automatically. Redis failures are logged without connection details.
Committed messages remain in the database, and subscribers reconnect with
bounded backoff. Shared admission remains fail-closed during an outage.

Pub/Sub is transient. Browsers reconnect and refresh history, and when enabled
also reconcile active history and lists every 30 seconds while visible. A
missed notification can therefore delay display until the next refresh.
Delivery ordering across publishers is not guaranteed. Continue to use a
single application worker in deployment until a separate approval is given.

For a two-process verification, set `XACIONA_WS_PG_BIN` and
`XACIONA_WS_OPENSSL` as described below and set `XACIONA_WS_REDIS_TEST_PORT`
to the port of a dedicated disposable loopback Redis instance with an
administrative default user. Run
`python -m pytest tests/integration/test_websocket_pubsub.py -q`. The test
creates a temporary ACL user and key prefix and removes them afterward.
Never use a shared Redis instance. The test covers duplicate notifications,
outage recovery, revoked membership and sessions, and crashed-worker presence.

For three paired latency runs, use
`python -m scripts.testing.ws_pubsub_latency --pg-bin <postgresql-18-bin> --openssl <openssl-executable> --redis-server <redis-server-executable>`.
This starts disposable local services and compares same-worker delivery with
opt-in cross-worker delivery using synthetic accounts. Results depend on the
host and workload.

The Windows local comparison used PostgreSQL 18, Redis 7, 10 senders and one
observer, with 120 sequential sends per run. The observer was on the sender
worker with Pub/Sub off and on a second worker with Pub/Sub on. Both modes
used shared Redis admission. Three alternating pairs produced these results.

| Run | Off P95 | On P95 | P95 overhead |
| --- | ---: | ---: | ---: |
| 1 | 54.22 ms | 75.93 ms | 40.04% |
| 2 | 54.41 ms | 73.14 ms | 34.42% |
| 3 | 58.04 ms | 75.45 ms | 30.00% |

These measurements include the extra worker and authorization work. They
exceed the historical 20% target and do not establish production acceptance.
Publication runs alongside local resolution to avoid delaying remote workers
until all local recipients have been resolved.

## Verification

`tests/test_websocket_security.py` exercises the local controls and a real WebSocket transport. The CI Redis job tests shared leases against a disposable Redis service. To run the PostgreSQL integration test locally, set `XACIONA_WS_PG_BIN` to the PostgreSQL 18 binary directory and `XACIONA_WS_OPENSSL` to the OpenSSL executable, then run `python -m pytest tests/integration/test_websocket_postgresql.py -q -s`. It creates and removes its own private cluster and never accepts an existing database target.

| Scenario | Coverage |
| --- | --- |
| Flooding, separate sessions and token refill | `tests/test_websocket_rate_limits.py`, `tests/test_websocket_security.py`, PostgreSQL integration |
| Multiple tabs and cleanup | Security and backpressure tests, Redis integration |
| Payload boundary and UTF-8 | Real Uvicorn transport and route tests in `tests/test_websocket_security.py` |
| Slow clients and history recovery | `tests/test_websocket_backpressure.py` and the history recovery test in the security suite |
| Authentication and session integrity | `tests/test_04_sessions.py`, `tests/test_08_host_csrf.py`, `tests/test_01_accounts.py` |
| Redis and PostgreSQL outages, worker death | Opt-in `tests/integration/test_websocket_failure_recovery.py` |
| Cross-process quota and admission | PostgreSQL and Redis integration tests |

The live failure tests also require `XACIONA_WS_VALIDATION_REDIS_URL` pointing to a dedicated disposable loopback Redis instance. They wait for real lease expiry after terminating a verified test worker. With Pub/Sub enabled, shared WebSocket admission retries Redis initialization after an outage. The default authentication-cache fallback still requires a process restart to re-enable Redis. Never point these tests at a shared or production service.

For an isolated load run, provide that same Redis URL in the environment and run `python -m scripts.testing.ws_validation --pg-bin <postgresql-18-bin> --openssl <openssl-executable>`. The runner creates its own PostgreSQL cluster, seeds synthetic sessions and measures staged connections, delivery latency, database transactions and process resources. It reports aggregate values only. The load run uses a single application worker for message delivery. Use the integration tests for cross-worker admission.

## Phase 5 and 6 verification

For repeated quiet-latency measurements and a 30-minute connection-churn soak,
run `python -m scripts.testing.ws_endurance --pg-bin <postgresql-18-bin> --openssl <openssl-executable>`
with `XACIONA_WS_VALIDATION_REDIS_URL` set to a dedicated disposable loopback
Redis instance. The runner creates its own private PostgreSQL cluster. Never
use a shared Redis instance. The [final completion review](FINAL-COMPLETION-REVIEW.md)
records the latest results and measurement limitations.

The isolated PostgreSQL 18 and Redis run opened 10, 25, 50, 100 and 250 connections without unexpected closures. The final stage used 50 synthetic users and two sessions per user. A seven-send session flood accepted six messages, closed with 1013, and produced no denied message row or observed broadcast. All connection, sender, renewal and active Redis lease counts returned to zero, and a new connection succeeded.

At 250 connections, sampled peak application RSS was 193.7 MiB, compared with 91.4 MiB before the run. RSS remained at 193.7 MiB at the last sample after five seconds idle. Queue and sender state was released, but a return to the original RSS was not demonstrated. Sampled peak queue depth was 8 and peak queued payload per connection was 5,525 bytes. The sampler observed at most five database connections, two active connections, no lock waiters and three pool waiters. Sampling can miss short peaks. Peak PostgreSQL CPU was 84.71% of one core, summed across its processes.

| 250-connection workload | Accepted/s | Mean ms | P50 ms | P95 ms | P99 ms | Max ms | Observed commits per accepted message |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Quiet | 7.94 | 125.56 | 126.84 | 181.18 | 181.18 | 181.18 | 3.33 |
| Moderate | 12.32 | 206.73 | 239.09 | 380.86 | 405.25 | 405.25 | 3.08 |
| Heavy permitted | 16.12 | 511.26 | 542.59 | 668.89 | 671.17 | 671.17 | 3.10 |

These short workloads include three, twelve and thirty messages respectively. Commit deltas include background and diagnostic work. The flood attempted 8.35 sends/s and rejected 1.19 sends/s. Denial auditing can write to the database.

The matched, settled 50-connection comparison used the historical pre-protection revision and the current revision with the same workload. P95 was 50.16 versus 77.33 ms for quiet, 115.49 versus 115.14 ms for moderate, and 149.82 versus 139.81 ms for heavy traffic. The quiet sample exceeded the 20% target by reaching 54.2% overhead. The other two samples were within target. The sample counts were 6, 24 and 30, so a longer representative run is needed before drawing a stable latency conclusion.

Concurrent PostgreSQL sends exposed a deadlock in conversation-state updates. Message writes now serialize per conversation on PostgreSQL. Presence visibility checks use batched read-only queries and run off the event loop. The privacy regression test compares the batched decisions with the existing per-user rules.

Compose configuration validation does not establish container runtime acceptance. Run the Compose integration job and the macOS CI check on their supported hosts before release. Cross-worker broadcasting requires the explicit opt-in described above.
