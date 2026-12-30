# PG-9.4 DR-08 root-cause correction

## Root cause

The earlier DR-08 implementations relied on probing TCP port zero or choosing/releasing an ephemeral TCP port. Windows does not guarantee that these destinations will produce `WSAECONNREFUSED`; error results can vary with the Winsock address and connection state. The port-zero assumption was therefore invalid.

## Corrected design

DR-02 and DR-08 now use Python `socket.socketpair()` to create a local stream pair. The probe closes one peer and confirms that `recv(1)` on the other returns `b""` (EOF). This tests the connection-closed signal without assuming a free TCP port, creating a listener, or contacting PostgreSQL.

DR-08 then performs a new, read-only `SELECT 1` against the validated loopback staging target. A PASS requires both the synthetic peer-closure signal and a successful fresh staging query.

## Evidence schema

The probe records `method=socketpair_peer_close_eof`, `signal=peer_closed_eof`, `error_type=PeerClosedEOF`, and no TCP port/error code. Timeouts, unexpected data, and socketpair creation errors do not pass.

## Safety

The synthetic probe does not modify services, PostgreSQL configuration, ACLs, credentials, databases, or application backend settings. The recovery query is read-only.
