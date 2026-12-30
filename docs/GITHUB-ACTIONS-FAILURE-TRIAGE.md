# GitHub Actions failure triage

The XACIONA public workflow runs a SQLite-backed Python matrix on Ubuntu and Windows. It does not execute maintainer-only PostgreSQL staging acceptance. It also performs JavaScript syntax checks and a SQLite-first container build.

## Why the December 28, 2026 run failed

The GitHub Actions run `52237041254` (commit `6fd6913`) shows the Python test step failed on all four OS/Python matrix combinations. The JavaScript and container jobs completed. The workflow page also reported warnings that several older action versions were running with the forced Node.js 24 runtime.

The failure annotations expose the failing pytest step but not the individual exception in the public page snapshot. Therefore, the exact test failure must be read from the JUnit artifact or job log; do not assume it is a coverage-plugin dependency problem. `requirements-dev.txt` already included `pytest-cov>=6.0` on the inspected branch.

## Download the failed test reports

With GitHub CLI installed and authenticated:

```powershell
gh run download 52237041254 --name test-reports-ubuntu-latest-py3.14 --dir .ci-failure-reports\ubuntu-py314
gh run download 52237041254 --name test-reports-windows-latest-py3.14 --dir .ci-failure-reports\windows-py314
```

Inspect failures from the JUnit XML:

```powershell
python -c "import xml.etree.ElementTree as E; from pathlib import Path; roots=[Path('.ci-failure-reports/ubuntu-py314/test-results.xml'),Path('.ci-failure-reports/windows-py314/test-results.xml')]; [(print('\n###',p),[(print(tc.get('classname'),tc.get('name'), (tc.findtext('failure') or tc.findtext('error') or '')[:6000])) for tc in E.parse(p).iter('testcase') if tc.find('failure') is not None or tc.find('error') is not None]) for p in roots if p.exists()]"
```

Alternatively, run `gh run view 52237041254 --log-failed` to retrieve the failed step logs. Remove `.ci-failure-reports` after diagnosis; it is local output and must not be committed.

## CI hardening in this update

- Upgrade first-party workflow actions to current Node 24-compatible major releases.
- Pin the test/coverage plugin to `pytest-cov>=7.1,<8` (supports Python 3.13 and 3.14).
- Verify pytest, pytest-cov and coverage are importable before the test suite runs.
- Use long traceback output and short test summaries on failures.
- Continue uploading JUnit and coverage reports with `if: always()`.

These changes improve compatibility and diagnostics; they do not claim to resolve an unidentified test failure until the JUnit failure details are reviewed and the subsequent GitHub run passes.
