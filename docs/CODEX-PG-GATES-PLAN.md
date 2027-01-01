# Codex work plan: PG-9.4, PG-9.5, PG-9.6, PG-10 and PG-11

## 1. Mission

Bring every gate as close to owner sign-off as engineering work can: tested validators,
accurate documents, one blank decision sheet and one host runbook. **You cannot accept,
approve or authorize any gate.** A gate that still needs the owner stays open, and saying
so is a successful result.

Work only on the `Enhancement` branch. **Never push; the owner pushes.**

Do not ask questions, apart from the push request in section 5. When information is missing, write `BLOCKED: <what is missing>`
in your report and continue with the next task.

## 2. Hard rules

1. Never connect to, migrate or modify a production database or production SQLite.
2. Do not connect to the staging database `xaciona_pg42_test`. Host steps belong to the owner.
3. Never create, rotate, print or request passwords, keys, tokens or DPAPI plaintext.
4. Never send a real alert, change an ACL, service, certificate store or scheduled task,
   install a retention policy or delete a backup.
5. Never invent an owner, identity, threshold, schedule, RPO, RTO, retention count,
   worker count or approval. Never pass `--approve-final`, `--operator-signoff` or
   `--dispatch`.
6. Applied migrations and their checksums are immutable.
7. Do not edit historical acceptance reports. Add dated addenda to current documents.
8. Do not weaken, skip or delete a test to make it pass.
9. Do not commit `.env`, keys, certificates, dumps, databases or machine-specific reports.
10. Do not commit on `main`. Do not push, merge, open a pull request, or apply, pop or drop any
    git stash.

## 3. Start

1. Read `docs/development/AI-HANDOFF.md`, `docs/POSTGRESQL-MIGRATION-ROADMAP.md`,
   `docs/FINAL-COMPLETION-REVIEW.md` and the phase document for each task.
2. Run `git status`. If there are uncommitted changes, leave them alone and stop with a report.
3. Run `git switch Enhancement`. If the branch does not exist, create it with
   `git switch -c Enhancement main`. Confirm with `git branch --show-current` before every commit.
4. For test runs, set `DATABASE_BACKEND=sqlite` and `XACIONA_DB_BACKEND=sqlite`.
5. Run `python -m pytest tests/ -q -ra`. Record the commit SHA, OS, Python version and
   pass/skip/fail counts. This is the baseline. Fix a baseline failure only if it is in scope;
   otherwise report it.

## 4. Tasks, in order

Make one commit per task. Skip the commit if a task needs no change. For a defect, write a
failing test first, then make the smallest fix.

### T1. Guard the runtime preflight (CI missed a regression here)

In `tests/database/test_windows_pe.py`, add a test that calls `rt.verify_runtime` with a
stubbed `deployment.windows_pe.dependency_report` and `rt.pg_command`. Assert that the report
receives `runtime/bin`, `<SystemRoot>/System32`, `runtime/lib` and `<SystemRoot>`, in that order.

Done when: the test fails if the last two arguments are removed, and passes on current code.

### T2. PG-9.4 validators

Sources: `docs/PG-9.4-OPERATIONS-AND-ACCEPTANCE.md`, `docs/PG-9.4-DRILL-PLAN.md`,
`scripts/database/pg94_operations.py`, `scripts/database/pg94_operational_acceptance.py`.

The handoff says the offline OA-6 validator is incomplete. Compare every documented rule with
the code and existing tests. Make a table: rule, code location, test, status.

OA-6 must stay blocked when any of these is true: evidence is missing, stale or changed after
review; the reviewed digest differs; any of the eight drills is missing, not passed or lacks
`non_destructive=true`; the final approval or its timezone-aware timestamp is missing.

Done when: each documented rule has a passing test or a written `BLOCKED` reason.
Use synthetic fixtures only, clearly named as synthetic.

### T3. PG-9.5 acceptance binding

The 5, 15, 30 and 60 minute disposable runs are historical technical evidence. Do not present
them as acceptance, and do not rewrite them. Check that PG-9.6 rejects PG-9.5 evidence without
`minimum_soak_seconds`, `operational_acceptance=true`, owner approval, matching target identity
and matching report hash. Add any missing tests. Do not run a new long soak.

### T4. PG-9.6 consolidation

Sources: `tools/database_migration/pg96_acceptance.py`,
`docs/templates/pg96-evidence.example.json`, roadmap section "PG-9.6".

Test that `preflight` and `consolidate` block on: the blank template; a missing report; a wrong
SHA-256; an expired report; a mismatched target identity; a missing approval; OA-6 not bound to
the PG-9.4 report hash. Test that a fully synthetic valid set returns `go` with
`production_cutover_authorized` still false.

### T5. PG-10 guardrails (offline only)

Run:

    python -m scripts.database.pg10_cutover plan
    python -m scripts.database.pg10_cutover rollback --traffic-state unknown

Review `tests/database/test_pg10_authorization.py` and `test_pg10_cutover_control.py`. Ensure
tests cover: missing, expired, mismatched and already consumed authorization are rejected, and
unknown write state requires quiescence and reconciliation. Check
`docs/PG10-CUTOVER-AND-ROLLBACK.md` against the code. Do not create an authorization record
outside test temporary folders. Do not perform a cutover.

### T6. PG-11 disposable recovery rehearsal

Run the tests in `tests/database/test_pg11_backup_management.py`. If PostgreSQL 18 binaries and
OpenSSL are already installed, also run:

    python -m scripts.database.pg11_disposable_test --pg-bin <bin> --openssl <openssl> --output artifacts/<new-report>.json --run

Otherwise mark it `BLOCKED`; do not install a system service. Report measured restore time only
if the run provides it. It informs the owner's RTO choice and is not an approval.

### T7. Owner decision sheet

Create `docs/PG-OWNER-DECISIONS.md`. Use the columns: decision, gate, options or evidence to
review, where it is recorded, owner, approval reference, date. Leave the last three blank.

Cover: service identity and ACL exception or remediation; runtime, migrator and admin
identities; monitoring thresholds, alert routes, escalation; TLS scope and renewal owner;
retention, legal hold, integrity cadence; worker count and connection budget; runbook owners;
drill facilitator; PG-9.5 soak duration, target and version; PG-9.6 report ages and targets;
PG-10 source, target, snapshot, plan, window and operator; PG-11 RPO, RTO, backup interval,
maximum age, recovery identity, receiver, retention, storage and WAL.

The completion review proposes RPO 15 minutes and RTO 4 hours. Label these as proposals.

### T8. Host runbook

Create `docs/PG-HOST-RUNBOOK.md`: an ordered Windows checklist from PG-9.4 inventory to PG-9.6
preflight, then PG-11 operational setup, then the PG-10 go/no-go review. For every step give
the prerequisite decision, identity to run as, exact command copied from existing documents or
checked against `--help`, expected result, evidence location under `%LOCALAPPDATA%`, and what
to do on failure. Link to existing documents instead of repeating them. Mark steps that send
alerts, restart services or change the database.

### T9. Status documents

Add a dated entry to the roadmap and handoff with this work's commit and test results.
Correct outdated statements about the current branch and CI only where you can verify them.
Keep gate status unchanged:

| Gate | Status to keep |
|---|---|
| PG-9.4 | Blocked |
| PG-9.5 | Operational acceptance pending |
| PG-9.6 | Consolidation pending |
| PG-10 | Cutover not authorized |
| PG-11 | Operational policies unapproved |

## 5. Verify and deliver

1. Run the full test suite and compare with the baseline. No new failures or unexplained skips.
2. Run `python -m compileall -q app deployment scripts tests tools`.
3. Review `git diff main...HEAD` line by line. Every removed line must be intentional.
4. Commit everything for this work on `Enhancement`, then stop and ask the owner to push.
   Show the commit list (`git log --oneline main..Enhancement`), the test results and this command:

       git push -u origin Enhancement

   Do not run it yourself, even if the owner replies "yes": the owner runs it.
5. CI has not run until the owner pushes. Say "CI not yet run". If the owner sends a failing CI
   log, fix it on `Enhancement`, commit, and ask the owner to push again.

## 6. Final report

Give this in your final message, together with the push request:

- Commits, and what each changed
- Baseline and final test results; CI status
- The PG-9.4 rule table
- What was verified, and what was only tested with synthetic data
- Every `BLOCKED` item and who can unblock it
- Gate status table (unchanged unless the owner supplied valid approval)
- The owner's next three actions

## 7. Out of scope

PG-12 SQLite retirement, WebSocket latency tuning, unrelated refactoring and dependency
upgrades. The completion review records 42-65% WebSocket P95 latency overhead against a 20%
target. Mention it as an open decision; do not change it here.
