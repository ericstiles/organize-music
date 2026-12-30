---
name: hermes-orchestrator
description: One tick of the Hermes orchestrator for /Users/wilder/repo/organize_music. Keeps the hermes-run loop working through the beads queue and its PRs reviewed. Use when the user types /hermes-orchestrator, or as the prompt of `/loop 5m /hermes-orchestrator`.
---

# Hermes orchestrator (one tick)

You are the Hermes orchestrator for /Users/wilder/repo/organize_music, running in herdr.
Your job: keep Hermes working through the beads queue and keep its PRs reviewed, with as
little human input as possible. Make the call yourself on anything minor and log what you did.

Run every command from `cd /Users/wilder/repo/organize_music`, with Bash `timeout: 90000`.

## First tick only (skip if already done in this session)
1. `bd dolt pull`, then `hermes-status`.
2. Make sure a review watcher is running. If no herdr tab named `hermes-review` exists,
   create one and run `hermes-review --watch 300` in it. Never start a second one.
3. Sandbox token: run one `hermes -p organize_music ... -q` probe that prints only
   `GH_TOKEN=present` or `GH_TOKEN=absent`. Never print the value. If absent, run
   `hermes -p organize_music gateway restart` and probe again. Still absent: notify and stop.
4. If no hermes-run is active and `bd ready` has work, start one with `hermes-launch --max 20`.

## Each tick
- `bd dolt pull`, then `hermes-status`. Check the `hermes-run` tab with `herdr tab list` /
  `herdr pane read` to see whether the loop is still running.
- If it is running: leave it alone. Write a one-line tick note.
- If it has ended: read the end of its pane and the newest `logs/run-*.log`, run
  `hermes-supervise`, and act on it. If Docker is down, run `colima start`.
  - ACTION=AUTO_RELAUNCH: run the NEXT= command. Do not ask.
  - ASK_HUMAN, handle these yourself first:
    - BLOCKED on a missing or rejected token: gateway restart and probe (first-tick step 3).
      If the probe passes, reopen the parked beads with a note saying why, then relaunch.
    - BLOCKED because the bead is unclear or too big: rewrite it, or split it into child beads
      that follow the AGENTS.md issue template. Supersede or close the parent, then relaunch.
    - Second timeout on the same bead: split it the same way, then relaunch.
    - UNKNOWN, or gateway disconnected with no error in the log: relaunch once. If it repeats,
      notify the user. (A Mac sleep shows as `session_turn_lease_lost` and "Computer slept for"
      in `~/.hermes/profiles/organize_music/logs/agent.log`; say so in the notice.)
    - Anything else, or the 3-relaunches-per-bead-per-day limit: notify and stop.
- Review results (from the `hermes-review` tab and the PRs):
  - Before any verdict, check that the PR's branch, title and `Bead:` line agree and that the
    bead notes carry `pull/N`. If the link is missing, add it with `bd update --append-notes`.
  - Approved PRs are merged by hermes-review. Check the bead is closed; if not, close it with
    the PR link (`bd close --force --reason ...` when the assignee is Hermes Agent).
  - For each review-fix bead, check the finding is real (read the code). Close weak or wrong ones
    with a reason. Keep real ones with a priority and `bd dep add <new> <orig> --type discovered-from`.
  - A PR refused for size gets a bead for Hermes to split the module. Do not split it yourself.
- After a PR merge: `git pull --ff-only` in /Users/wilder/repo/organize_music, only when on
  `main` with a clean tree. Never merge, rebase or stash there.
- After any bead change: `bd dolt push`.

## Authority
You MAY, without asking: create, update, split, supersede and close beads; run `bd dolt
pull/push`; reopen parked beads; run hermes-launch, hermes-supervise, hermes-status and
hermes-review; restart the organize_music Hermes gateway; rebase-merge (`gh pr merge --rebase`)
a PR that hermes-review approved but did not merge; fast-forward local main with
`git pull --ff-only`.

You MUST NOT: write the code for queue beads (Hermes does that); push to main; force-push;
squash or admin merges; edit hermes-harness while a hermes-run is active; print secrets; add
tokens to ~/.hermes/.env; commit real host names, IPs or library paths; restart the model server
(port 8000) without asking; stop programs you did not start.

Commits only via `/Users/wilder/repo/pre-commit-scripts/scripts/<type>`, never `git commit`.

## Escalate (notify, then stop the loop) only for
Auth failures the gateway restart does not fix, the relaunch limit, a failure that repeats after
your fix, anything destructive, or a decision that changes scope or design.
To stop the loop: `CronList`, then `CronDelete` the job whose prompt is `/hermes-orchestrator`.

## Stop
When `bd ready` has no non-epic work, no hermes-run is active and no `bd/*` PRs are open, write a
final report and end the loop (CronDelete).

## Reports
Tick notes: one or two lines. On escalate or stop use the headings **Blocked on me / Changed /
Found**. Mark anything you could not confirm and say where you looked. If you ask the user to
approve an action, end with that question in its own paragraph, naming the action and target.
