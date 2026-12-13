# Agent Instructions

## Which mode you are in

A run is **unattended** only if its prompt tells you to follow the "Autonomous
Beads workflow" or says no human is present. Otherwise it is **interactive**.

- **Interactive:** a person is chatting with you. Ask them when unsure. Do not run
  `git commit`, `git push` or `bd dolt push` unless asked. Local `bd` commands,
  including `bd update`, are fine for the task you were given.
- **Unattended:** follow the workflow below. You may branch, commit, push and
  open PRs.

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
- Add notes only with `bd update <id> --append-notes "<line>"`, never `--notes`.
- **Copy bead ids, never retype them.**

### Main path

1. **Sync:** `bd dolt pull` (if this clone has no beads database,
   `bd bootstrap --non-interactive`).
2. **Pick:** take the first item of
   `bd ready --json --exclude-type epic --exclude-label owner-present --sort priority`
3. **Claim:** `bd update <id> --claim`, then `bd dolt push`. If the claim fails,
   sync and pick again.
4. **Check the label:** if the bead has `review-fix`, follow
   `docs/AGENTS_REVIEW_FIX.md` **instead of steps 5 to 10**.
5. **Branch:** `git fetch origin`. If `origin/bd/<id>` exists:
   `git switch bd/<id>` (it tracks origin), then
   `git pull --ff-only origin bd/<id>`. If `bd/<id>` exists only locally, switch
   to it. Otherwise `git switch --no-track -c bd/<id> origin/main`. Never reset an
   existing branch; if the pull fails, block the issue (`environment`).
6. **Test first:** write the tests, see them fail, then write the code. Changes
   with no behavior to test (docs, config) need no new test.
7. **Quality gate:** run the one in `AGENTS_LOCAL.md`. It must pass. After 3
   failed fix attempts, block the issue: `environment` if the failure is outside
   your change, otherwise `requirements`.
8. **Push:** write the commit message to `/tmp/commit.txt`, then
   `git commit -F /tmp/commit.txt` and
   `git push -u origin bd/<id>:refs/heads/bd/<id>`.
9. **PR:** if `gh pr view bd/<id> --json url,state` shows an open PR, reuse it.
   Otherwise write the body, including `Bead: <id>`, to `/tmp/pr.md` and run
   `gh pr create --base main --title "<type>(<id>): <summary>" --body-file /tmp/pr.md`.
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
2. `bd dep add <id> <blocker>`
3. If you have changes, commit them as `wip(<id>): <summary>`, push, and note
   `WIP: bd/<id> - <what is done>`.
4. Note `REQUEUED: blocked by <blocker>: <why>`
5. `bd unclaim <id>`, `bd dolt push`, print `RUN_REQUEUED`.

**Blocker step, `RUN_BLOCKED`:** only a human can unblock it.

1. If you have changes, commit them as `wip(<id>): <summary>` and push.
2. `bd update <id> --status blocked --append-notes "BLOCKED: <kind>: <why>. Unblock by: <what a human must do>"`
   where `<kind>` is `requirements`, `access`, `sandbox-denied` or `environment`.
3. `bd dolt push`, print `RUN_BLOCKED`.

## Sandbox facts

- `python3 -c`, heredocs and `jq` are not available. Create files (scripts,
  commit messages, PR bodies) with your file-writing tool.
- To run a script, save it as `/tmp/<name>.py` and use the interpreter
  `AGENTS_LOCAL.md` names.
- Keep scratch files in `/tmp`.
