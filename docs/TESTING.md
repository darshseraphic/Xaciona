# Testing and continuous integration

This document describes the tests that contributors can run locally, the checks
that GitHub Actions runs for every push and pull request, and the operator-only
acceptance work that must remain outside public CI.

## 1. Local development setup

Use Python 3.13 or 3.14. From the repository root:

### Windows PowerShell

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

If PowerShell activation is restricted, invoke the environment's interpreter
directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests/ -q
```

### Linux and macOS

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

## 2. Run the checks locally

Compile the application and tests:

```sh
python -m compileall -q app tests
```

Run the full test suite:

```sh
python -m pytest tests/ -q
```

Run a focused module while developing:

```sh
python -m pytest tests/test_01_accounts.py -q
python -m pytest tests/test_12_account_controls.py -q
python -m pytest tests/database/test_sqlite_backend.py -q
python -m pytest tests/database/test_postgresql_migrations.py -q
```

When Node.js 22 or newer is installed, check every browser JavaScript asset:

```sh
for file in app/static/*.js; do node --check "$file"; done
```

GitHub Actions runs this JavaScript syntax check on an Ubuntu runner. The
application itself does not require Node.js at runtime.

## 3. What GitHub Actions runs

The workflow is [`.github/workflows/ci.yml`](../.github/workflows/ci.yml). It
runs on pushes, pull requests and manual `workflow_dispatch` requests.

| Job | Runner | Check | Visitor-visible result |
|---|---|---|---|
| Python tests | Ubuntu and Windows; Python 3.13 and 3.14 | Compile Python sources and run `pytest tests/` with the SQLite backend | Test log, JUnit XML and coverage XML artifacts |
| Browser JavaScript syntax | Ubuntu; Node.js 22 | Run `node --check` on each `app/static/*.js` file | Per-file syntax-check log |
| Container build | Ubuntu | Validate `docker compose config` and build the SQLite-first Docker image | Compose validation and Docker build log |

The Python jobs use only ephemeral CI test data and explicitly set
`XACIONA_DB_BACKEND=sqlite`. JUnit and coverage reports are uploaded as Actions
artifacts for 14 days, including when a test job fails. A visitor can open the
repository's **Actions** tab, select a workflow run and inspect the job logs or
download the test artifacts. The CI status badge in the root README links to
the workflow history.

The workflow is intentionally a continuous-integration and build-validation
workflow, not a deployment pipeline. It does not publish container images,
create releases, deploy servers, access production/staging databases, or make
production database changes.

## 4. Tests deliberately not run by public CI

The following checks require an operator-controlled environment, credentials,
real infrastructure or explicit operational authorization. They must not be
wired into a public workflow that runs on untrusted pull requests:

- PG-9 PostgreSQL staging/disposable-clone acceptance that uses a local
  PostgreSQL service, staging schema/ledger, migration roles and DPAPI-resolved
  operator credentials.
- PG-9.3 backup/restore and controlled PostgreSQL restart/recovery drills.
- Production SQLite backup/restore, PostgreSQL cutover, or any write against a
  staging or production database.
- Physical-device, Wi-Fi/LAN, TLS trust-installation, browser camera or media
  tests.
- HTTP/WebSocket load and soak tests that target an operator-managed host.

For PG-9.2's accepted runtime scope, see
[`PG-9.2-APPLICATION-RUNTIME.md`](PG-9.2-APPLICATION-RUNTIME.md). Its report is
host-local acceptance evidence, not a GitHub Actions artifact. To repeat that
acceptance, follow the Windows instructions in the phase document and ensure
the runner creates and removes a generated disposable clone. Never point it at
production SQLite or apply its pending migrations directly to the staging
source.

## 5. Interpreting CI results

- A green Python job means the SQLite-backed test suite passed on that exact
  operating-system/Python combination. It does not prove PostgreSQL staging
  runtime behavior.
- A green frontend job means the checked JavaScript files parse successfully.
  It does not replace browser/device testing.
- A green container job means the Compose file parses and the image builds. It
  does not deploy the container or prove a production host is configured
  securely.
- Coverage XML is a measurement artifact, not a coverage threshold or a
  security certification. No percentage is represented as a release gate.
- A skipped PostgreSQL live-runtime test in public CI is expected because the
  workflow forces SQLite and intentionally supplies no staging credentials.

Configure branch protection or a ruleset in GitHub repository settings to
require the Python, frontend-syntax and container-build checks before merging.
The workflow file alone does not enable branch protection.
