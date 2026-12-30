# Agent Instructions

## Which mode you are in

A run is **unattended** only if its prompt tells you to follow the "Autonomous
Beads workflow" or says no human is present. Otherwise it is **interactive**.

- **Interactive:** a person is chatting with you. Ask them when unsure. Do not run
  `git commit`, `git push` or `bd dolt push` unless asked. Local `bd` commands,
  including `bd update`, are fine for the task you were given.
- **Unattended:** follow the workflow below. You may branch, commit, push and
  open PRs. The git steps in Beads blocks and "Session Completion" sections
  (`git pull --rebase`, a bare `git push`) are for interactive sessions. They
  do not apply to these runs: use only the git commands in this workflow.

## Pointers

- **Read `AGENTS_LOCAL.md` first:** interpreter, quality gate, layout, commit
  types and conventions. It overrides conventions and commands in this file,
  **never the Hard limits**.
- Filing a new issue: follow `docs/AGENTS_NEW_ISSUE.md`.

## Autonomous Beads workflow

For unattended runs only.

### Hard limits

- **No human is present.** Never ask a question or wait for confirmation. A reply
  without a tool call ends the session.
- One issue per run.
- Never merge PRs and never push to `main`.
- Never force-push, except `--force-with-lease` to your `bd/<id>` branch after
  rebasing it on `origin/main`. Rebase only to resolve a conflict with `main`.
- Never skip, delete or loosen a test to make the quality gate pass.
- **Never replace notes** (`bd update --notes` is blocked: it erases the PR link).
  Only `bd update <id> --append-notes "<line>"`. To tick a checklist item,
  append `- [x] <item>: <evidence>`; never rewrite old lines. Pass no `@file` to
  a bd flag unless `bd <cmd> --help` says it reads files. After every bd write,
  verify with `bd show <id>`; if it did not land, fix it or print `RUN_BLOCKED`.
- **Copy bead ids, never retype them.**
- Never write real host names, IP addresses, usernames or home or library paths
  into notes, PR text, commit messages or files: use the environment variable
  `AGENTS_LOCAL.md` names for them (e.g. `$PI_HOST`).
- `<id>` is always the full bead id exactly as `bd show` prints it, repo
  prefix included (e.g. `fix(myrepo-a1b.2): ...`), never a short form. Use it
  the same way in the `bd/<id>` branch, the `Bead: <id>` line, the PR title and
  every commit subject, which is `<type>(<id>): <summary>` like the PR title.

### Main path

If your prompt says `hermes-run` already did steps 1, 3 and 5 (an `OPENING` section with
the output), skip those steps and start at step 4. If it says the opening stopped at a
step, do the steps from there on yourself; a claim it reports is already yours.

1. **Sync:** `bd dolt pull` (if this clone has no beads database,
   `bd bootstrap --non-interactive`).
2. **Pick:** take the first item of
   `bd ready --json --exclude-type epic --exclude-label owner-present --sort priority`
   If your prompt gives another pick command, use that one; if it says
   `Work issue <id>`, take that issue.
3. **Claim:** `bd update <id> --claim --json`, then `bd dolt push` (so the host
   sees the claim at once), then verify with `bd show <id>`. If the claim fails,
   sync and pick again.
4. **Check the label:** if the bead has `review-fix`, follow
   `docs/AGENTS_REVIEW_FIX.md` **instead of steps 5 to 10**.
5. **Branch:** `git fetch origin`. If `origin/bd/<id>` exists:
   `git switch bd/<id>` (it tracks origin), then
   `git pull --ff-only origin bd/<id>`. If `bd/<id>` exists only locally, switch
   to it. Otherwise `git switch --no-track -c bd/<id> origin/main`. A new bead
   always starts on a new branch from `origin/main` in a clean tree: never
   continue new work on another bead's branch, and never carry uncommitted
   changes from an earlier bead onto it (commit them as WIP on the branch they
   are on and push it; never delete uncommitted work; stage by path, never
   `git add -A`). Never reset an existing branch. If the pull fails,
   do not commit, reset or push: block the issue (blocker step, `environment`,
   with the git error).
6. **Test first:** write the tests, see them fail, then write the code. Changes
   with no behavior to test (docs, config) need no new test.
   Run only the tests for the code you changed while iterating, and run the full
   quality gate once, at the end (step 7). At each milestone (tests written, tests
   pass) run `bd update <id> --append-notes "PROGRESS: <milestone>"`: the
   harness's time limit is extended while files are written, commits made or such
   notes added. Scratch files in `/tmp` do not count.
7. **Quality gate:** run the one in `AGENTS_LOCAL.md`. It must pass. After 3
   failed fix attempts, block the issue (blocker step): `environment` if the
   failure is outside your change, otherwise `requirements`.
8. **Push:** write the commit message to `/tmp/commit.txt`, then
   `git commit -F /tmp/commit.txt` and
   `git push -u origin bd/<id>:refs/heads/bd/<id>`.
9. **PR:** if `gh pr view bd/<id> --json url,state` shows an open PR, reuse it.
   Otherwise write the body, including `Bead: <id>`, to `/tmp/pr.md` and run
   `gh pr create --base main --title "<type>(<id>): <summary>" --body-file /tmp/pr.md`.
   The body names the new tests and pastes their failing output from step 6.
10. **Finish:** `bd update <id> --append-notes "PR: <url>"`, `bd dolt push`. Leave
    the issue `in_progress`. Print the PR URL on its own line, then `RUN_DONE` on
    its own line, and stop.

**If `bd dolt push` is rejected** (at any step): `bd dolt pull` and retry once. If
someone else now holds your issue, pick again. If it is rejected again, print
`RUN_BLOCKED` and stop.

### Ways to stop

Print the marker alone on its own line. Success is `RUN_DONE` (step 10).

**`NO_READY_WORK`:** the pick list is empty after syncing.

**Requeue step, `RUN_REQUEUED`:** another bead must be finished first.

1. If that bead does not exist, file it per `docs/AGENTS_NEW_ISSUE.md`.
2. `bd dep add <id> <blocker>`. If bd says the dependency
   `already exists with type` another one: `bd dep remove <id> <blocker>`, add
   it again, and name the old type in the note of step 4.
3. Leave the clone clean (the next run works in it). With changes but no branch:
   `git switch --no-track -c bd/<id> origin/main`. If `git status --porcelain`
   lists anything: `git add -A && git commit -m "wip(<id>): <summary>"`. If
   `git log origin/main..bd/<id>` lists commits:
   `git push -u origin bd/<id>:refs/heads/bd/<id>` and note
   `WIP: bd/<id> - <what is done>`.
4. Note `REQUEUED: blocked by <blocker>: <why>`
5. `bd unclaim <id>`, `bd dolt push`, check `git status --porcelain` is empty,
   print `RUN_REQUEUED`.

**Blocker step, `RUN_BLOCKED`:** only a human can unblock it.

1. Commit any changes as in requeue step 3 and push them, leaving
   `git status --porcelain` empty.
2. `bd update <id> --status blocked --append-notes "BLOCKED: <kind>: <why>. Unblock by: <what a human must do>"`
   where `<kind>` is one of `requirements`, `access`, `sandbox-denied`, `environment`.
3. `bd dolt push`, print `RUN_BLOCKED`.

## Sandbox facts

- `python3 -c`, heredocs and `jq` are not available. Create files (scripts,
  commit messages, PR bodies) with your file-writing tool.
- To run a script, save it as `/tmp/<name>.py` and use the interpreter
  `AGENTS_LOCAL.md` names.
- Keep scratch files in `/tmp`.
