# PG-8.6 — Query and Index Performance Profiling

**Scope:** Read-only evidence collection against a dedicated local PostgreSQL staging database.

## What the profiler records

- PostgreSQL version, database/schema/runtime-role identity and database size.
- Per-table estimated row counts, relation sizes and aggregate `pg_stat_user_tables` counters.
- Per-index definitions, validity/uniqueness/primary-key flags, size and aggregate `pg_stat_user_indexes` counters.
- `EXPLAIN (FORMAT JSON, COSTS TRUE)` plans for representative XACIONA query shapes.
- Sequential timing samples and pool checkout latency for the same query shapes.

The query shapes cover case-insensitive user lookup, session resolution and session listing, message history, membership and conversation state, upload approvals, security audit history, rate-limit lookup, poll vote counts and security alerts.

## Safety and interpretation

The runner requires `xaciona_app`, a local host (`127.0.0.1` or `localhost`) and a database matching `xaciona_pg*_test`. Every query runs inside a confirmed `SET TRANSACTION READ ONLY` transaction and is rolled back before its connection lease is returned.

Plans use `EXPLAIN` without `ANALYZE`; no query execution plan includes actual row payloads. The report does not include SQL text, bind values, usernames, session tokens, passwords or row contents. It records only timing distributions, plan-node/index names and aggregate catalog statistics.

A zero-scan index is not a drop recommendation. PostgreSQL usage counters are cumulative only since the recorded statistics reset and may represent a short or sparse staging workload. Planner estimates and staging data volume must also be considered.

No index is added or removed in PG-8.6. A schema change requires a separate evidence review, a new forward-only migration, before/after workload measurements, and regression acceptance. Existing applied migrations must not be edited.

## Run

Use the combined Windows runner documented in `docs/PG-8.7-LOAD-TESTING.md`. Its single JSON report contains both the PG-8.6 profile and PG-8.7 load results.
