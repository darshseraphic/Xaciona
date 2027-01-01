# PG-9.4 OA-1 Follow-up — Runbook

Machine and account identifiers are redacted in this documentation copy.

## Why this follow-up exists

The first OA-1 report found that the expected `XacionaPostgreSQL18` service was absent. It discovered `postgresql-x64-18`, running as `NT AUTHORITY\NetworkService`, with the data directory `C:\Program Files\PostgreSQL\18\data`. The initial ACL inventory did not inspect that actual data directory; it inspected the documented candidate under `C:\ProgramData\XACIONA\PostgreSQL\18\data` instead.

The report also found inherited `ReadAndExecute` entries for `<local sandbox-users group>` on the application data directory and its `files` and `uploads_tmp` subdirectories. The first report did not resolve that group's membership.

This follow-up resolves those evidence gaps without changing the host.

## Run

From an elevated PowerShell session at the Xaciona repository root:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\scripts\database\windows\Invoke-PG94OA1FollowUp-ReadOnly.ps1
```

The script defaults to the repository path recorded by the first OA-1 report. Override `-RepositoryRoot` if the checkout is elsewhere.

## What it collects

- All discovered PostgreSQL Windows services, including actual service name, start account, state, PID, service command line and `-D` data directory.
- ACLs on each actual PostgreSQL data directory parsed from its service command line.
- The effective application data path chosen using Xaciona's documented environment-variable precedence, plus ACLs on that path, `files` and `uploads_tmp`.
- Local group membership for named non-built-in groups appearing in application directory ACLs (including `CodexSandboxUsers`).

## Safety

The collector does not start, stop, restart, install or reconfigure services. It does not modify ACLs, open credential files, connect to PostgreSQL, inspect database contents or switch the application backend. It writes only timestamped JSON and Markdown reports under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA1`.

The output includes local account names, service command paths and ACL metadata. Review it before sharing beyond the administrators/operators who need it.
