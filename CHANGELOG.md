## 2026-12-28 — Public GitHub Actions CI scope and visitor reports

- Keep GitHub Actions limited to checks that run safely on hosted runners: cross-platform SQLite-backed pytest, Python compilation, browser JavaScript syntax validation, Docker Compose configuration validation, and a SQLite-first container image build.
- Add Python 3.13/3.14 and Ubuntu/Windows test matrix jobs, plus downloadable JUnit and coverage XML artifacts for visitors and contributors.
- Add CI contract regression tests to prevent operator-only PostgreSQL acceptance, staging credentials, image publication, or deployment from being wired into public CI.
- Document the difference between GitHub CI and operator-controlled PostgreSQL staging, backup/restore, physical-device, load/soak, and production cutover acceptance.
- Replace stale SPECRI/Node.js testing and release instructions with XACIONA Python/FastAPI guidance.
- Add the live GitHub Actions status badge to the project README.
- No database migrations, staging/production writes, image publishing, server deployment, or production cutover are performed by these changes.

# Changelog

## 2026-12-25 — Pre-push repository readiness

- Move the PG-6 read-only storage diagnostic from the repository root to `tools/diagnostics/`.
- Remove the accidental root-level `cls` file containing a saved ANSI-colored Git diff.
- Add GitHub Actions continuous integration for the full test suite on Ubuntu and Windows with Python 3.13/3.14.
- Add a non-root, SQLite-first Docker image and loopback-bound Docker Compose deployment with persistent application data.
- Document container startup, host allowlisting, TLS reverse-proxy requirements, and persistent-volume handling.
- Record explicitly that CI does not publish or deploy images and that PG-9/PG-10 production readiness and cutover remain pending.
- No production database switch, PostgreSQL service deployment, or data migration is performed by these repository-readiness changes.

## 2026-12-24 — PG-7.7 runtime wrapper schema gate

- Updated `PG7-Run-RuntimeAcceptance.ps1` to require the PG-7.6 VerifyOnly report to show schema version `0004`, no pending migrations, installed security functions, and a verified audit chain.
- This aligns the PowerShell preflight with the Python PG-7.7 runtime prerequisite check and the forward-only authentication/session privilege migration.
- No database data, migration SQL, credentials, staging keys, or startup markers are changed by this patch.
