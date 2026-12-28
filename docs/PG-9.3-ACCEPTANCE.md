# PG-9.3 Acceptance Record

**Acceptance date:** 28 December 2026  
**Result:** **PASSED**  
**Staging database:** `xaciona_pg42_test`  
**Production cutover:** Not authorized

## Final evidence

| Area | Accepted result |
|---|---|
| Custom-format backup | 762,905 bytes; SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff` |
| Database restore | 34 tables restored; no table-count differences |
| Migration ledger | Exact source/restore match at `0006`; six applied records; zero mismatch |
| Audit chain | Verified |
| Key continuity | Audit/rate-limit/TOTP key markers verified |
| TOTP decryption | 2 ciphertexts decrypted successfully |
| Durable data | 3 entries / 108 bytes; manifest matched; zero mismatches |
| PG-6.3 waiver identities | 5 current missing IDs matched all 5 historical waiver identities |
| Unclassified missing payloads | 0 |
| Orphaned payloads / size mismatches | 0 / 0 |
| Restart recovery | Passed; existing pool reconnected, read query succeeded, table counts unchanged |
| Source safety | Staging database/files/keys and production SQLite unchanged |

## Reports

Final recovery report:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`

Restart drill report referenced by the final recovery run:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG93-restart-drill-20261228-110915-809-ce094c86da33.json`

The first restore run returned `review_required` while exact PG-6 identity evidence and restart attestation were not yet wired into final acceptance. It was superseded by the final `passed` report above.

## Migration ledger interpretation

The source and restore both contain migrations `0001`–`0006`. The application registry includes `0007` and `0008`, which remain pending on the staging database. This is accepted because the applied source migrations form a valid checksum-verified prefix and the restored ledger matches it exactly. PG-9.3 does not migrate staging.

## PG-6.3 waiver interpretation

PG-6.3 operator-waived five unavailable legacy payload transfers. The identity-level manifest stores SHA-256 hashes of the five file IDs, not the raw identifiers or content. All current missing file IDs match the manifest. The legacy payload bytes remain unavailable and are not claimed as restored.

## Scope boundary

PG-9.3 proves a staging backup/restore and controlled pool-recovery path. It does not enable production PostgreSQL traffic, point-in-time recovery, replication, automatic failover, scheduled backup retention, or production cutover. PG-11 remains the separate backup-management phase; PG-10 remains the separate cutover authorization gate.
