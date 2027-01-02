# Repository instructions

## Git
- Work on the `Enhancement` branch. Never commit on `main` or merge into it.
- Do not commit until the user says "commit", even if the work looks finished.
- On "commit", list the changed files and what was done, propose a message,
  and wait for the user to approve or replace it.
- Do not push until the user says "push". "Commit" does not mean "push".
- One approval covers one commit or push only.
- Never force-push, reset, discard changes or touch stashes without approval.

## Safety
- Never change services, accounts, ACLs, certificates, scheduled tasks or a
  non-disposable database without explicit approval. Do not run elevated commands.
- Never read, print or commit secrets, keys, `.env` files or anything in `data/`.
- Never invent approvals, owners, thresholds, schedules or test results.
- Never change applied migrations.
- Do not weaken rate limits, authorization or session checks.

## Quality
- Check `git status` before starting and leave unrelated changes alone.
- Make the smallest change that solves the task. Ask before adding dependencies.
- Add a test for each bug fix. Never delete, skip or weaken a test to pass.
- Run related tests and report passed, failed, skipped and not run.
- Say plainly what is untested or blocked.