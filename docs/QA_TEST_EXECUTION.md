# XACIONA QA and test execution guide

This guide separates repeatable automated checks from operator-controlled
acceptance work. A test is complete only when its actual environment and result
are recorded; an offline test or a CI result must not be represented as live
PostgreSQL or production acceptance.

## 1. Automated application regression

Use Python 3.13 or 3.14 and install `requirements-dev.txt`. From the project
root:

```sh
python -m compileall -q app tests
python -m pytest tests/ -q
```

The full suite uses an isolated SQLite test database created by the test
fixtures. It covers account lifecycle, authentication and TOTP, messaging,
groups, file operations, polls, request security, audit behavior, backend
contracts, migration definitions, database configuration, startup behavior
and repository hygiene.

## 2. Public GitHub Actions checks

The workflow in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs
on pushes and pull requests. It performs:

1. Python compilation and the SQLite-backed pytest suite on Ubuntu and Windows
   with Python 3.13 and 3.14.
2. Browser JavaScript syntax validation with Node.js 22.
3. Docker Compose configuration validation and a SQLite-first image build.

JUnit and coverage XML reports are uploaded as downloadable run artifacts. The
root README's CI badge and the repository Actions tab show the latest public
workflow result.

Public CI has no staging database credentials and never runs the operator's
PG-9 Windows acceptance or recovery scripts. It performs no deployment, image
publication or production database modification.

## 3. Operator-only PostgreSQL acceptance

PostgreSQL runtime tests require the controlled local PostgreSQL environment,
separated owner/migrator/app roles, a verified staging source, credentials
resolved by the Windows operator tooling, and a generated disposable database.
They are intentionally outside the GitHub workflow.

The accepted PG-9.2 evidence is documented in
[`PG-9.2-APPLICATION-RUNTIME.md`](PG-9.2-APPLICATION-RUNTIME.md). The accepted
run passed 22 runtime tests, verified migration ledger `0001`–`0008`, reported
zero known runtime gaps and removed its disposable clone. The host-local JSON
report should remain in the operator's protected reports directory unless it
has been explicitly sanitized for publication.

PG-9.3 backup/restore and restart recovery must use the relevant operator
runbook and disposable target. Never use a CI runner to access production or
staging records.

## 4. Manual environment validation

The following work cannot be fully proven by GitHub-hosted unit-test runners:

- Browser behavior on the target desktop/mobile browsers and actual devices.
- Two-device LAN reachability, Wi-Fi client isolation, firewall behavior and
  real TLS certificate trust.
- Camera/microphone permissions and WebSocket behavior over the target network.
- Restore continuity for database files, uploaded objects and external keys.
- HTTP/WebSocket load and soak behavior on representative deployment hardware.

Record the tested commit, environment, versions, inputs, observed outcome and
known limitations. Redact secrets, user data and internal addresses before
sharing results.

## 5. Reporting test results

For each change, record:

- The exact command or GitHub Actions run URL.
- Operating system and Python version.
- Passed, failed, skipped and errored test counts.
- Whether the run used SQLite unit fixtures, a disposable PostgreSQL clone or a
  real operator environment.
- Relevant artifact/report location and cleanup result.

Do not claim that a phase is accepted solely because the general application
suite is green. Follow the acceptance criteria and evidence requirements for
the relevant migration phase.
