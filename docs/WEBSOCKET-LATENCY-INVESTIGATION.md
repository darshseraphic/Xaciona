# WebSocket latency investigation

The 20% P95 overhead target and existing acceptance gates remain unchanged.
The results below are local measurements on Windows using Python 3.14 and
disposable PostgreSQL 18.7. They do not establish staging or production acceptance.

## Method

The paired benchmark compares baseline `61fac6b` with the working implementation.
Each pair starts fresh application processes against the same private database,
alternating execution order. It uses one worker, Redis shared admission disabled,
10 synthetic clients, and 120 sequential messages per process, spaced 250 ms apart.
Latency measures send to receipt of the matching broadcast. Three pairs were run
before and after the changes on the same machine. Credentials were generated for
the disposable cluster and are excluded from the results.

The reusable driver is `scripts/testing/ws_latency_compare.py`. Supply a local
checkout or archive of the baseline containing the pg95 workload harness and
local PostgreSQL 18 and OpenSSL binaries. The driver creates and cleans up its
own cluster and does not accept a database connection string.

```powershell
python -m scripts.testing.ws_latency_compare --baseline-root <baseline-directory> --baseline-label 61fac6b --pg-bin <postgres-bin-directory> --openssl <openssl-executable>
```

## Results

| Pair | Before baseline P95 | Before current P95 | Before overhead | After baseline P95 | After current P95 | After overhead |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 24.41 ms | 34.30 ms | 40.52% | 33.17 ms | 34.63 ms | 4.40% |
| 2 | 32.25 ms | 39.10 ms | 21.24% | 23.54 ms | 30.34 ms | 28.89% |
| 3 | 22.60 ms | 32.81 ms | 45.18% | 25.60 ms | 29.91 ms | 16.84% |

Median paired overhead fell from 40.52% to 16.84%. **The target remains unmet
in one of three final pairs.** Baseline variation is substantial, so the paired
percentages alone cannot establish consistent compliance. Final current P50
values were 25.99, 23.63 and 23.23 ms, and P99 values were 37.40, 43.63 and
34.52 ms respectively.

An additional three-pair run of the reusable driver after the fix produced
baseline/current P95 values of 23.27/28.79, 25.09/27.60 and 29.76/28.58 ms.
The corresponding overheads were 23.72%, 10.00% and -3.97%. One pair again
exceeded the target, so consistent compliance remains unverified.

## Profile and changes

A separate instrumented 120-message run recorded 9.84 ms per quota check,
10.13 ms per message-processing transaction and 4.63 ms per authentication
lookup on average. These are overlapping wall-clock measurements of individual
functions, not additive latency percentiles. The quota check performed two
bucket reads and two upserts per message, plus ordered PostgreSQL advisory locks.

The implementation batches the locked bucket reads and upserts, and commits quota
consumption and message storage in one transaction. Session and active-user
revalidation remains immediately before message processing. Denials still commit
their audit events, and failed writes roll back the transaction. Rate policies,
limits, authentication checks, payload limits and deployment defaults are unchanged.
The longer-lived quota locks now cover the message transaction, so contention
under heavier workloads remains a consideration for staging validation.

## Verification

The focused WebSocket unit and transport suite passed 35 tests. All three
WebSocket PostgreSQL integration tests passed against disposable PostgreSQL 18.
The local Python 3.14 regression suite passed 1,328 tests with 17 skipped
for unavailable or opt-in environments. The first sandboxed run had one
Windows password-pipe failure; that test passed outside the sandbox. The final
regression run used a unique pytest temporary directory to avoid a Windows
temporary-directory permission error. Other platforms and fresh CI remain pending.
