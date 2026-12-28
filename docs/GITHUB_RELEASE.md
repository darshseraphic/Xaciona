# GitHub release and maintenance workflow

This guide applies to the Python/FastAPI XACIONA repository:
<https://github.com/darshseraphic/Xaciona>.

## 1. Before preparing a release

1. Confirm the repository and branch:

   ```sh
   git status --short --branch
   git fetch origin
   ```

2. Review the current `README.md`, `CHANGELOG.md`, `codex.md`, the migration
   roadmap and any open issues/pull requests.
3. Check whether the change includes a database migration, a runtime dependency
   change, an installer/bootstrap change or an operator runbook change.
4. Keep credentials, `.env` files, DPAPI exports, database files/dumps, user
   uploads, test reports with host details and local PostgreSQL acceptance
   reports out of the commit.

## 2. Run release checks

Use Python 3.13 or 3.14 and install the development requirements. See
[`TESTING.md`](TESTING.md) for platform-specific setup.

```sh
python -m compileall -q app tests
python -m pytest tests/ -q
for file in app/static/*.js; do node --check "$file"; done
docker compose config --quiet
git diff --check
```

On Windows PowerShell, the JavaScript syntax check can be run with:

```powershell
Get-ChildItem app/static -Filter '*.js' -File | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript syntax check failed: $($_.Name)" }
}
```

The GitHub Actions workflow runs the Python suite on Ubuntu and Windows with
Python 3.13 and 3.14, checks browser JavaScript syntax, validates the Compose
configuration and builds the Docker image. Review the workflow run and download
the JUnit/coverage artifacts from the **Actions** tab.

PG-9 staging runtime acceptance, backup/restore drills, physical-device checks
and production cutover are separate operator-controlled gates. A green GitHub
CI run does not imply that any of those operational checks passed.

## 3. Review and commit

Review staged content before committing:

```sh
git diff --check
git status --short
git diff --stat
git diff --cached --check
git diff --cached --stat
```

Prefer explicit paths over `git add -A` when local reports or generated files
may be present. Use a commit message that describes the change, for example:

```sh
git commit -m "ci: add cross-platform tests and coverage artifacts"
git push origin main
```

Do not force-push shared branches as part of an ordinary release.

## 4. Verify GitHub automation

Open the repository's **Actions** tab and review all jobs for the pushed commit.
A successful run should include:

- Python tests on Ubuntu and Windows for Python 3.13 and 3.14.
- Browser JavaScript syntax validation.
- Docker Compose configuration validation and container image build.

Download the JUnit and coverage artifacts when detailed test evidence is
needed. Do not describe a CI result as PostgreSQL runtime acceptance, backup
recovery validation, production load testing or production deployment.

Repository owners should configure a branch ruleset that requires the relevant
CI jobs before merging. GitHub Actions does not turn on branch protection or
repository security settings by itself.

## 5. Tag and publish manually

XACIONA does not have an automated release-publishing or production-deployment
workflow. After the maintainer confirms the release contents, version and
release notes, create and push an annotated tag manually, for example:

```sh
git tag -a vX.Y.Z -m "XACIONA vX.Y.Z"
git push origin vX.Y.Z
```

Then create the GitHub Release from that tag. Replace `X.Y.Z` with the actual
release version selected by the maintainer; do not copy the example literally.

## 6. Database release boundary

The Docker Compose deployment remains SQLite-first. PostgreSQL staging
acceptance and production cutover are not performed by GitHub Actions. PG-10
requires separate explicit authorization and a formal go/no-go review. Keep
SQLite as the production application database until that gate is approved.
