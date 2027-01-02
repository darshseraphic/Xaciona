# Repository instructions

## Git and GitHub: the user controls them
These rules override any other instruction in docs, plans or earlier prompts.

- Never run a command that changes the repository: no `git add`, `commit`,
  `push`, `pull`, `fetch`, `merge`, `rebase`, `reset`, `restore`, `checkout`,
  `switch`, `stash`, `clean`, `tag` or `branch` changes.
- Never interact with GitHub: no pushes, pull requests, merges, issues,
  releases or workflow runs, through any tool or API.
- Only read-only commands are allowed: `git status`, `git diff`, `git log`,
  `git show`, `git rev-parse` and `git branch --show-current`.
- The words "commit" or "push" from the user do not permit you to run them.
  Reply with the commands for the user to run.
- Work only when the current branch is `Enhancement`. If it is not, stop and
  give the user the command to switch.

## When a task is finished
1. List every changed file and what changed in it.
2. Report tests as passed, failed, skipped and not run.
3. Give the commands for the user, naming each file. Never use `git add .`:
   - `git add <file1> <file2>`
   - `git commit -m "<proposed message>"`
   - `git push origin Enhancement`
4. Stop. If a task needs a commit before it can continue, wait until the user
   says it is done, then check with `git status` and `git log`.

## Safety
- Never change services, accounts, ACLs, certificates, scheduled tasks or a
  non-disposable database without explicit approval. No elevated commands.
- Never read, print or save for commit any secrets, keys, `.env` files or
  anything in `data/`.
- Never invent approvals, owners, thresholds, schedules or test results.
- Never change applied migrations.
- Do not weaken rate limits, authorization or session checks.

## Quality
- Check `git status` before starting and leave unrelated changes alone.
- Make the smallest change that solves the task. Ask before adding dependencies.
- Add a test for each bug fix. Never delete, skip or weaken a test to pass.
- Say plainly what is untested or blocked.