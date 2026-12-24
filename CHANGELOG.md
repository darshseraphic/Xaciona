# Changelog

## 2026-12-24 — PG-7.7 runtime wrapper schema gate

- Updated `PG7-Run-RuntimeAcceptance.ps1` to require the PG-7.6 VerifyOnly report to show schema version `0004`, no pending migrations, installed security functions, and a verified audit chain.
- This aligns the PowerShell preflight with the Python PG-7.7 runtime prerequisite check and the forward-only authentication/session privilege migration.
- No database data, migration SQL, credentials, staging keys, or startup markers are changed by this patch.
