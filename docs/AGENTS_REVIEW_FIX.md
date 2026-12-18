# Review-Fix and Rebase-Fix Issues

Read this when your claimed issue has the label `review-fix`. It replaces steps
5 to 10 of the "Autonomous Beads workflow" in [AGENTS.md](../AGENTS.md). All the
hard limits there still apply.

`hermes-review` creates these when it rejects a PR. The issue names the PR number
`N`, the branch `bd/<T>` and the original issue `T`. `F` is your issue.

Your branch is `bd/<T>`, never `bd/<F>`. Wherever AGENTS.md pushes `bd/<id>`
(WIP commits in the requeue and blocker steps), push this branch instead:
`git push origin bd/<T>:refs/heads/bd/<T>`.

## Review fix

1. Check out the EXISTING branch without resetting it:
   `git fetch origin && git switch bd/<T> && git pull --ff-only origin bd/<T>`.
   Never branch from `main`. If this fails, do not commit, reset or push: block
   `F` (blocker step, kind `environment`, with the git error).
2. Read the review: `gh pr view <N> --comments` and the issue's checklist.
3. Fix every point, tests first for each bug. Run the quality gate from
   `AGENTS_LOCAL.md`. Tick items with
   `--append-notes "- [x] <item>: <evidence>"`; never rewrite old lines.
4. Commit and `git push origin bd/<T>:refs/heads/bd/<T>`. Do NOT open a new PR,
   force-push, or change the PR title or its `Bead: <T>` line.
5. `bd update <F> --append-notes "PR: <url>"`, then check with `bd show <F>` and
   `bd show <T>` that both have their `PR:` line. `bd dolt push`. Do NOT close
   `F` or `T`. Print the PR URL on its own line, then `RUN_DONE` on its own line.
6. A point you cannot fix in this PR's scope: file a new issue (see
   [AGENTS_NEW_ISSUE.md](AGENTS_NEW_ISSUE.md)) and say so with
   `gh pr comment <N>`.

## When a point depends on another open bead

If a point can only be fixed by fixing what open bead `B` describes (check with
`bd list` and `bd search`):

- **`B` is unclaimed:** fix it here. `bd update <B> --claim`, then
  `bd update <B> --append-notes "Fixed in PR <url> via review-fix <F>"` (that
  exact line; the reviewer closes `B` on merge, so do NOT close it). Name `B` in
  the commit message and in `gh pr comment <N> --body "Also fixes B: <why>"`.
- **`B` is claimed by someone else:** do not touch it. Requeue `F` behind `B`
  (requeue step). In place of its branch step,
  commit and push anything uncommitted to `bd/<T>`
  (`git push origin bd/<T>:refs/heads/bd/<T>`), never delete that branch, note
  `WIP: bd/<T> - <what is done>` on `F` if you pushed, and leave
  `git status --porcelain` empty. Name `B` and its assignee in the `REQUEUED:`
  note.

## Rebase fix

Issues labelled `review-fix` and `rebase-conflict`, titled
`Rebase PR #N onto main (T)`: the PR only conflicts with `main`.

1. Check out the branch as in step 1 above.
2. `git rebase origin/main`, resolving each conflict to keep the intent of both
   sides. Run the quality gate.
3. `git push --force-with-lease origin bd/<T>:refs/heads/bd/<T>`. Force-push
   only this way, after a rebase, and only to that branch.
4. Change nothing else, then record the PR link as in step 5 above.
