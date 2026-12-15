# XACIONA PG-5.6 Host Header and Fixture-Cleanup Hotfix

## Diagnosis

The PG-5 data import and reconciliation are already committed and passed. The remaining runtime acceptance failure occurred in the WebSocket handshake.

XACIONA's `AllowedHostMiddleware` and `/ws` route require a Host header that is in `XACIONA_ALLOWED_HOSTS` (by default: `localhost`, `127.0.0.1`, `::1`, and `xaciona.local`) and an Origin matching that host. Starlette's `TestClient.websocket_connect()` builds relative WebSocket URLs using `ws://testserver`, even when the HTTP `TestClient` was created with `base_url="http://127.0.0.1"`. Without an explicit Host override, the middleware rejects `testserver` and closes the socket. This explains the `WebSocketDisconnect`.

The rejected-host audit log then tries to access `security_audit_events` as `xaciona_app` and encounters `InsufficientPrivilege`. PG-7 owns security/audit persistence permissions. This PG-5 hotfix does **not** grant the app role access to audit tables; it fixes the test harness to use an already-allowlisted host, avoiding a false rejected-host path.

## Changes

1. Add an explicit `Host` header (`127.0.0.1`, derived from the TestClient base URL) to both sender and recipient WebSocket probe headers.
2. Keep the `Origin` header aligned with the same authority. This continues to exercise the real XACIONA host/origin middleware; it does not bypass it.
3. Make the `finally` cleanup independently verify and report cleanup of the random probe sessions, temporary message sentinel, exact temporary DM, temporary directional block, and conversation-state rows.
4. Keep fixture identifiers in memory only. Reports do not contain message bodies, cookies, raw tokens, token hashes, user IDs, or session IDs.
5. Strengthen the PowerShell orchestrator's acceptance gate: it now requires session cleanup counts, DM cleanup, restored conversation state, the runtime cleanup check, and WebSocket disconnect cleanup.
6. If an HTTP response is interrupted after a temporary DM is committed, cleanup only removes a run-window candidate with the exact canonical DM name, creator, and expected two-member pair.

## Files replaced

- `tools/database_migration/pg5_runtime_acceptance.py`
- `tests/database_migration/test_pg5_runtime_acceptance.py`
- `scripts/database/windows/PG5-Run-MessagingMigration.ps1`

## Apply instructions

Extract the ZIP into the XACIONA repository root and allow these three files to be replaced. Do not rerun `-Apply`; PG-5 data is already committed. Do not drop or recreate the staging database.

Before rerunning the runtime probe, inspect the previous failed probe's possible residual fixtures with the read-only SQL shown in the implementation guide. The previous implementation's `finally` block attempted cleanup but did not populate all cleanup report flags, so inspect the actual target rather than infer cleanup from those old flags.

Then rerun `-VerifyOnly` using the original successful PG-5 data apply report:

```powershell
$PG51 = Join-Path "$env:LOCALAPPDATA\XACIONA\PG5-Reports" "PG51-preflight-20261215-191848-643-06fdb3e0.json"
$ApplyReport = Join-Path "$env:LOCALAPPDATA\XACIONA\PG5-Reports" "PG5-messaging-apply-20261215-195812-858-fae10c6e.json"

.\scripts\database\windows\PG5-Run-MessagingMigration.ps1 `
    -PG51Report $PG51 `
    -StateMigrationReport $ApplyReport `
    -VerifyOnly
```

## Validation

- Python compilation: passed.
- PG-5 messaging tests plus PG-5.6 runtime helper tests: 19 passed.
- Host/origin helper test uses XACIONA's real `host_allowed()` and `same_origin_request()` validators.
- Windows PowerShell and live PostgreSQL execution were not available in the patch-authoring environment; host acceptance remains pending.

## Safety

- No SQLite files or rows are changed.
- No PostgreSQL application data is re-imported.
- No security/audit table grants are added.
- No production cutover is authorized.
- If runtime still fails after this hotfix, preserve the committed PG-5 data and continue with `-VerifyOnly`; do not repeat `-Apply`.
