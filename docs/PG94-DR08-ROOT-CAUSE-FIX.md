# PG-9.4 DR-08 root-cause correction: deterministic loopback refusal

## Root cause

The previous implementation selected an ephemeral TCP port by binding a local
socket, closed that socket, and then connected to the released port. That
introduced a race with Windows TCP dynamic-port allocation and local endpoint
reuse. Success depended on how the local Windows networking stack treated the
released ephemeral endpoint. Replacing `connect_ex` with blocking `connect`, or
adding retries, did not remove that race.

## Correction

The probe now connects to `127.0.0.1:0` using a blocking TCP socket. Port zero is
reserved: a normal TCP `bind` to port zero asks the operating system to select
an ephemeral port; it does not create a listener on TCP port zero. Therefore,
there is no ephemeral-port reservation/release race and no ordinary local TCP
service can own the target. The probe reports success only when the completed
socket operation produces an explicit connection-refused result (Windows
WSAECONNREFUSED 10061 or POSIX ECONNREFUSED 111). Timeouts, permission errors,
address errors, and all other outcomes remain failures.

DR-02 and DR-08 use the same probe primitive so the two drills cannot drift into
different socket semantics.

## Safety

- Only `127.0.0.1` is contacted.
- TCP destination port is 0.
- No application payload is sent.
- No configured PostgreSQL/application port is contacted.
- No service, database, ACL, credential, certificate, or backend setting is
  modified.
- DR-08's subsequent staging verification remains a fresh read-only `SELECT 1`.

## Files changed

- `scripts/database/pg94_operational_acceptance.py`
- `tests/database/test_pg94_operational_acceptance.py`

## Verification scope

The patch must pass the focused PG-9.4 tests on the target Windows host. This
package itself does not claim live Windows or production acceptance.
