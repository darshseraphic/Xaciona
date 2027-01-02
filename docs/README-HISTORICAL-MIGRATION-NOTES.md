# Historical README migration and CI notes

These excerpts preserve the former README's time-specific observations.
Use the [migration roadmap](POSTGRESQL-MIGRATION-ROADMAP.md) for current gate
status and the [README](../README.md) for current setup. Historical CI results
do not establish the status of a newer commit.

## 7. PostgreSQL modernization roadmap

The [migration roadmap](POSTGRESQL-MIGRATION-ROADMAP.md) is the authority
for historical phase evidence and current operational gates. PG-3 through PG-8
were accepted in their recorded staging scope. PG-9.1 through PG-9.3 were
accepted, while PG-9.4 and PG-9.6 remain blocked and PG-9.5 awaits operational
acceptance. PG-10 engineering and limited-scope rehearsal are documented;
production cutover requires separate authorization. PG-11 operational policy
approval and PG-12 retirement remain open.

## 8. Historical migration evidence and scope exclusions

The [PG-9.3 acceptance record](PG-9.3-ACCEPTANCE.md) and
[PG-10 closure review](PG10-REPRESENTATIVE-DATA-REHEARSAL.md#wp-12-closure-review)
describe the original staging and disposable source scopes. The five PG-6.3
file payloads remain unavailable. Their metadata and message references were
preserved and their identities reconciled. The WP-7 source had no populated
messages, files, polls or TOTP ciphertext, so its acceptance does not establish
those cases for that source. Keep protected evidence outside Git.



### PG-9.3 staging backup/restore acceptance

On 28 December 2026, the local PostgreSQL staging target `xaciona_pg42_test` passed the PG-9.3 disposable backup/restore acceptance. The accepted custom-format backup was 762,905 bytes (SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`). The restored database contained 34 tables and matched the source's six applied migrations (`0001`–`0006`) exactly. The audit chain and cryptographic key markers verified, two TOTP ciphertexts decrypted, and the durable-data manifest matched.

The same acceptance reconciled all five missing legacy file payload identities against the explicit PG-6.3 operator-waiver manifest; there were no unclassified missing payloads, orphaned payloads or size mismatches. These five payload contents remain unavailable and excluded; identity reconciliation does not mean their bytes were recovered. The controlled restart report verified recovery of the existing application connection pool after an operator-performed PostgreSQL restart, successful read-only query, and unchanged table-count snapshot.

This historical staging evidence does not authorize production backup scheduling or cutover. PG-11 subsequently delivered disposable backup, restore and point-in-time recovery tooling; operational approval remains pending. See the [PG-11 guide](PG11-BACKUP-OPERATIONS.md). See [`docs/PG-9.3-DISASTER-RECOVERY.md`](PG-9.3-DISASTER-RECOVERY.md) and [`docs/PG-9.3-ACCEPTANCE.md`](PG-9.3-ACCEPTANCE.md).



### Public GitHub Actions CI scope

The [CI workflow](../.github/workflows/ci.yml) runs the Ubuntu and Windows Python
matrix, browser checks, disposable Redis admission, PostgreSQL Compose and
Windows native deployment checks. Python jobs upload JUnit and coverage reports.
The latest inspected [branch run](https://github.com/darshseraphic/Xaciona/actions/runs/53023772414)
at `e977425` passed the Python, Redis, browser and Compose jobs. The Windows
native job failed and macOS was cancelled. The local Windows rehearsal fix has
passed, and a fresh GitHub run is still required.

PostgreSQL application runtime acceptance for the designated staging host,
operator DPAPI checks, service restart drills and production cutover are not run by public CI.
They require separate authorization and protected evidence. CI does not deploy
to production. See [workflow history](https://github.com/darshseraphic/Xaciona/actions/workflows/ci.yml).
