# Filing a New Issue

Every issue an agent creates follows this template. A later agent sees only the
issue text and [AGENTS.md](../AGENTS.md), so nothing may be implied. Fill every
section, or write `N/A: <reason>`; never leave a `<placeholder>`.

Run `bd list --all` first and do not file a duplicate.

```bash
bd create "<title>" -t bug|task -p <0-4> --deps discovered-from:<id> \
  -d "<sections 1-9>" --design "<sections 10-13>" --acceptance "<section 14>" --silent
```

Pass no `@file` to a `bd` flag unless `bd create --help` says it reads files.
List the new ids in the PR body and in your final message.

## Description (`-d`)

1. **Goal**: one sentence, the fix or capability delivered.
2. **Why**: one or two sentences; do not restate a parent epic.
3. **Current state**: what exists now, with `file:line` references, the current
   behavior, and what was already tried.
4. **Repro** (bugs only): the exact commands or a short script, then
   **Expected:** and **Actual:** (with the error or trace). No repro, no bug.
5. **In scope**: the behaviors or components to change.
6. **Expected to modify**: the paths. Touching any other file needs a note in the
   PR body saying why.
7. **Out of scope / Forbidden**: adjacent work to leave alone, and what needs a
   new bead instead (new dependencies, schema changes, public API changes,
   anything `AGENTS_LOCAL.md` lists). Do not repeat the stack or quality gate.
8. **Base branch**: `main`, or the exact branch or PR it must be based on.
9. **Tests first**: name each regression test (file and function). The
   implementer writes these first, sees each FAIL for the stated reason, then
   makes them PASS. The PR body lists the test names and pastes the failing
   output. Never weaken or delete an existing test; if one contradicts the issue,
   say which and file it as a spec conflict.

## Design (`--design`)

10. **Approach**: patterns or helpers to reuse, with paths.
11. **Invariants**: what must not break.
12. **Edge cases**: what must be handled.
13. **Produces for downstream**: the interface other beads rely on.

## Acceptance (`--acceptance`)

14. One `[ ]` line per check a test can assert (exact output, exit code or
    status), one test per check, plus:
    - `[ ] <exact command> passes`
    - `[ ] the quality gate from AGENTS_LOCAL.md passes`
    - `[ ] git diff --stat shows only the Expected-to-modify paths (or the PR body
      explains each other one)`

## Standing rules

- Write it for an agent with no access to your session.
- Name the files to change, the tests, and the exact quality-gate command (copied
  from `AGENTS_LOCAL.md`) in the issue. An agent that has to find them spends model
  turns exploring, and a turn costs minutes on the local model.
- Size it to one PR in one run. If it crosses subsystems or would not fit, split
  it before filing.
- Dependencies go in the graph, never only in prose: `--deps blocked-by:<id>` for
  what must land first, `discovered-from:<id>` for what you found while working.
- Priority by impact: data loss or security is P1, wrong behavior is P2, polish
  or docs is P3.
- While working an issue, if you need files outside its Expected to modify in
  another subsystem, or an assumption fails: file a new issue for the extra work
  and finish the original scope. If you cannot finish without it, use the requeue
  step. Do not expand scope.
