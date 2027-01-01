# PG-8 – COMPLETED: Connection Pooling and Database Optimization

**Status** **COMPLETED – ACCEPTED** for the historical staging scope.

PG-8 covers PostgreSQL connection pooling, transaction and connection lifecycle,
health and observability, query and index profiling, and bounded database load.
The implementation and acceptance utilities are under `scripts/database/pg8_*`.

The [migration roadmap](POSTGRESQL-MIGRATION-ROADMAP.md#roadmap-overview) records
staging acceptance. The acceptance utilities and their regression tests are
available in `tests/database/`. Protected host reports remain outside Git and
must be independently checked before a new operational decision.

PG-8.7 measured synthetic read-only database traffic. HTTP and WebSocket
application load were evaluated separately under PG-9.5. Neither result authorizes
production cutover. See the [PG-9 readiness record](PG-9-ARCHITECTURE.md).
