# Review: Batch runner part 1 — move supports `dst_root` purge (dnl.10.1)

Paired review of `organize_music-dnl.10.1` (part 1 of 4 of the batch runner,
catalogue id P4-4-R). Review target is ONLY the diff of PR #170
(`gh pr diff 170`; branch `bd/organize_music-dnl.10.1`, rebase-merged as
`ae44b0e`, 2026-12-28): two files, `src/organize_music/ops/move.py` (+28/−8,
200→220 lines) and `tests/ops/test_move_purge.py` (new, 304 lines in the PR
state). Both read line by line.

Note: PR #170 was first rejected by `hermes-review` (dnl.10.1 note: "changes
needed; review-fix organize_music-9p4"). The diff reviewed here already
contains the 9p4 fix (device/walk checks bounded at the destination base,
with a missing-base skip) and is the final merged state.

## Verdict

**APPROVE WITH FINDINGS.** The diff matches the spec sentence for sentence,
keeps every safety net intact (no-replace renames, destination resolved and
validated under the purge directory, collision checks, preconditions before
the first disk change), and the tests were written first (the PR body pastes
the RED run). Two findings:

- **F-1 (P2, filed as `organize_music-2yq`)** — the row a committed purge move
  leaves behind (`status='present'`, mirrored relative path) is not
  representable in the DB as "parked in the purge folder"; the next scan
  flips it to `missing` (probe below), contradicting plan §6.9
  (`WEB_UI_PLAN.md:500-502`).
- **F-2 (P3, tracked by `organize_music-71d`, closed by merged PR #174)** —
  the PR shipped with no crash-matrix test of the purge path; 71d added the
  move-level crash-recovery tests and the purged shapes to the batch crash
  matrix.

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch `dnl.4`,
`dnl.6` and `dnl.8` recorded).

## What the diff does

- `_dest_base(ctx, op)` (`move.py:40-45`): the base directory a destination
  resolves under — `ctx.purge_dir` when `params['dst_root'] == 'purge'`,
  else `ctx.root` (the default for every other value or an absent key).
- `_planned` (`move.py:72-114`): the destination is
  `resolve_target(base, dst_rel)`; a purge target that fails validation
  (`InvalidPath`) is refused with `INVALID_INPUT` and `mark_changed=False`
  (nothing touched), while a library target still raises as before. The
  same-device check and `_missing_parents` walk are now bounded at `base`
  (the 9p4 fix); a missing base yields a non-existent ancestor, so the device
  check is skipped and no directory is created above the base.
- `_intent`/`_staged`/`_applied` (`move.py:117-164`): `dst_path` is built
  from `base` (mkdir loop, the no-replace rename, case-only via→dst, and the
  destination verification/commit).
- The test file: `MoveEnv` (on-disk library + migrated DB + planned op,
  `:57`) and 7 tests — the 5 named in the PR body plus the 2 added by 9p4
  (created_dirs bounded below the purge dir; missing purge dir creates
  nothing above it and leaves the op in `intent`).

## Mapping (spec item → code → status)

Sources compared: dnl.10.1 "What to do" (the plan sections quoted in the
bead), plan §6.4 (`WEB_UI_PLAN.md:393-395`, unit preconditions) and §6.9
(`:484-504`, purge folder), `paths.py:83-97` (`resolve_target`).

| Contract item | Code | Status |
|---|---|---|
| "support `dst_root` 'purge' in move.py" | `_dest_base` `:40-45`; used in all four steps | match |
| "the destination is under `config.purge_dir`" | `_dest_base` returns `ctx.purge_dir` (the `OpContext` field, `context.py:34`; wired from `config.purge_dir` at `batch_handler.py:172`, `cli_serve.py:83`, `web/app.py:96`, `web/rename_confirm.py:112`) | match (the op sees config via its context) |
| "validated by `paths.resolve_target` against `purge_dir`" | `move.py:94-95` `resolve_target(base, dst_rel)` (symlink refusal + canonical containment, `paths.py:65-97`) | match |
| "a target that resolves outside `purge_dir` is refused with the existing error code for a bad target" | `move.py:96-101`: `except InvalidPath` → `_fail(ctx, op, "INVALID_INPUT", mark_changed=False)`; `INVALID_INPUT` is the documented bad-target code (plan §8 `WEB_UI_PLAN.md:537`, "request fails validation") | match |
| "existing `dst_root` values behave exactly as before" | non-purge: `base == ctx.root`; `InvalidPath` re-raised (`:99-100`); the new `ancestor.exists()` guard (`:111`) is a no-op for library moves (the walk always stops at the existing root); `:290` parametrizes `'library'` and an absent key | match |
| "Out of scope: no batch runner, no handler, no planner changes; do not create `ops/batch_runner.py`" | the diff touches exactly `move.py` + `tests/ops/test_move_purge.py` | match |

## Checklist (every item answered, with evidence)

1. **Compare the code with the plan sections quoted in dnl.10.1, line by
   line.** [x] All six spec sentences mapped in the table above; every one
   matches (including the two test-file "Files" entries and the out-of-scope
   list). No rewrite needed.
2. **Every state transition this part adds has a crash-matrix test
   (FaultyFs before and after each fs call), followed by recovery and
   assert_consistent; "not applicable" if no disk changes.** [x] — finding
   **F-2**: the move op performs disk changes, so this is applicable, and
   the PR's own test file has no fault-injection test (all 7 use `RealFs` /
   `_RecordingFs`). The state table itself is unchanged (this part adds no
   state or transition — the purge move walks the existing
   `planned → intent → [staged] → applied → committed` against a new base),
   and the phase-1 library-move crash matrix (`tests/ops/test_move.py`) is
   untouched, but the purge path had no fault-injection coverage in the PR.
   After the merge, `organize_music-71d` (merged PR #174) closed the gap:
   `test_purge_original_crashing_after_the_rename_recovers` /
   `test_purge_original_crashing_before_the_rename_rolls_back` (FaultyFs
   before and after the rename, `recover_all`, idempotent second pass;
   `assert_consistent` made purge-aware in `tests/support/invariants.py`)
   and the purged shapes in the batch crash matrix
   (`tests/ops/test_batch_runner_crash.py`, every fs call faulted,
   `recover_all` + `assert_consistent`). Linked
   `bd dep add organize_music-71d organize_music-dnl.10.1 --type
   discovered-from`.
3. **No path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand search of
   the full diff for `rename|replace|unlink|remove|rmtree|move|delete`:
   every hit is prose, the `MOVE` constant / `plan_move_params` /
   `kind="move"` strings, the unchanged `ctx.fs.rename_noreplace` context
   lines, or the test fixture's `shutil.rmtree(env.purge_dir)` on pytest
   `tmp_path` (test-only, not a library path). Zero new filesystem-mutation
   calls in `src/`. The purge destination resolves under `purge_dir`
   (escape and symlink refusal), is collision-checked (DB `path_key`
   `_dst_taken` `move.py:184-190` plus `entry_exists` `:104`), and the
   rename is no-replace; `_cleanup_empty_dirs` (unchanged) only `rmdir`s
   empty source folders in the library, stopping before the root.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before
   the first disk change.** [x] `_planned` re-checks the source stat
   (`move.py:79-83`) and the row `status`/`row_version` (`:84-88`) before
   the op may transition to `intent` (the first disk change, the
   mkdir/rename in `_intent`); the `INVALID_INPUT` refusal is
   `mark_changed=False` with no write preceding it (only `resolve_target`
   reads). Plan §6.4:394-395 ("all preconditions, collision checks, and
   space checks for a unit run before its first disk change") holds, and the
   9p4 fix kept the device/walk checks in `_planned`. `_applied` re-verifies
   the destination's size/mtime before committing (`:150-154`).
5. **Errors are explicit with the documented codes; no bare except, no
   `except: pass`.** [x] The diff adds exactly one `except` —
   `except InvalidPath` (`move.py:96`) — either re-raised (non-purge,
   unchanged) or converted into an explicit `_fail` with the documented
   `INVALID_INPUT` code (plan §8 `:537`); nothing is swallowed. No bare
   `except` and no `except: pass` in the diff or the file (plan §8:560's
   "no except whose body is just pass" test passes in the suite). The other
   move-op codes are unchanged: `PRECONDITION_FAILED`/`COLLISION` (plan §8
   `:539-540`), `CROSS_DEVICE` (documented in plan §6.4 "Errors that stop
   the batch", `WEB_UI_PLAN.md:399`), `NEEDS_ATTENTION` (§8 `:546`). The
   tests assert `out.error_code == "INVALID_INPUT"` (`:229`, `:243`).
6. **Tests were written first and cover the failure cases listed in
   dnl.10.1.** [x] The PR body pastes the RED run ("4 failed, 2 passed"
   against origin/main's move.py; the escape cases raised `InvalidPath`
   unhandled, the landing cases landed in the library root). All three
   spec-listed cases are present: lands under `purge_dir` (`:182`); a purge
   target escaping with `..` is refused and touches nothing (`:215`, plus
   the absolute-path variant `:229`); a move without `dst_root` is unchanged
   (`:290`, parametrized `'library'` / absent key). Extras beyond the spec:
   new purge subfolder (`:200`), `created_dirs` bounded below the purge dir
   (`:244`), missing purge dir → `OSError` propagates, nothing created above
   it, source intact, op left in `intent` for a retry (`:260`). This run:
   13 passed (test_no_unsafe_calls + test_move_purge).
7. **New files are 200 lines or fewer, signatures typed, no dead code.**
   [x] The one new file, `tests/ops/test_move_purge.py`, is 304 lines in the
   PR state — outside the file-limit glob `src/**/*.py` (`AGENTS_LOCAL.md`
   File limit; same treatment as the 580-line test file in `dnl.8`).
   `move.py` grew 200→220 lines (net +20): exactly at the ratchet allowance
   (`max(10%, 15)` of 200) and under the 300 cap —
   `scripts/check_repo_rules.py` exits 0 (this run). dnl.10.1's gate note
   records 216 (before the 9p4 fix added 4 lines); the next change to
   `move.py` must shrink or split it. All new signatures are typed
   (`_dest_base` `:40`; every test-file function annotated); no dead code
   (the `InvalidPath` import is used at `:96`; every helper is called).

## Probe (this run, `/tmp/probe_dnl111.py`)

One-file library; a purge move commits (src == dst, `dst_root='purge'`, the
shape `plan_art` persists); then `reconcile.diff` runs exactly the way
`scan_handler` does (`scan_job.py` `_all_rows` + `walk_library` — the purge
folder is never scanned, §6.9:503):

```
move op state: committed | error: None
row after purge move: path='Artist/Album/01 Track.mp3' status='present' row_version=2
file in purge folder: True | file in library: False

reconcile.diff(disk=[], rows=[purged row]) ->
  Action(kind='missing', file_id=1, entry=None)
```

The next scan flips the purged row to `missing` (F-1).

## Quality gate

This run (repo at `origin/main` `c6fdeae` + this review's doc):
`ruff check .` → All checks passed; `ruff format --check .` → 252 files
already formatted; `pytest -q` → **1197 passed, 2 skipped, 5 warnings**.
`tests/test_no_unsafe_calls.py` + `tests/ops/test_move_purge.py` → **13
passed**. `scripts/check_repo_rules.py` → exit 0. (PR #170 reported
1157 passed, 2 skipped at merge time; the difference is the merges since.)

## Findings

**F-1 (P2, design gap — filed as `organize_music-2yq`, linked
discovered-from dnl.10.1).** The DB cannot represent that a row's file is
parked in the purge folder: `files.status` CHECKs
`'present'|'missing'|'changed'|'gone'` and the `path_key` unique index covers
every non-`gone` row (`migrations/0001_initial.sql:11,30`), and
`files_write.update_path` (which the purge commit reuses, `move.py:162`)
changes nothing but `path`/`path_key`/size/mtime/`row_version` — so a
committed purge move leaves a `present` row whose path is the mirror
relative path, indistinguishable from a library row at that path. The next
scan then (probe above) produces `missing` for it, contradicting plan §6.9
`WEB_UI_PLAN.md:500-502` ("The DB records each purged original's path, and
the UI marks it 'not found' once it's gone; nothing breaks"). Consequences:
the Drift page lists deliberately purged files as missing; "forget"
(`status='gone'`, `path NULL`) would permanently destroy the record, making
byte-exact restore (`organize_music-2ft.1`) impossible; `moved_externally`
can reassign the `missing` parked row to a different file matching by
size+hash; and a new library file at the same relative path collides with
the parked row's `path_key` (invariant I1), so reassignment is the only
non-erroring resolution. Non-blocking for the merged PR (which is safe in
itself); it must be fixed before purge batches reach the real library.

**F-2 (P3, non-blocking — tracked by `organize_music-71d`, closed "merged
PR #174").** The PR's own test file carries no crash-matrix test of the
purge path (no FaultyFs before and after each fs call, no recovery, no
`assert_consistent`). The state table is unchanged by the PR, so the gap is
a coverage one, not a behavior one; 71d (filed from the dnl.10.3 crash-matrix
work) closed it after the merge: move-level crash-recovery tests (crash
before/after the rename of a purged original, `recover_all`, idempotent
second pass) plus the purged shapes in the batch crash matrix (every fs call
faulted, `recover_all` + `assert_consistent`, purge-aware invariants).

## Considered and not filed

- **Undo of a purge move:** `run_move` always resolves the SOURCE against
  `ctx.root` (`move.py:74,121,126`); the inverse of a purge move needs its
  source under the purge directory. The undo planner
  (`organize_music-d6y.1`) is not built yet — the first consumer will meet
  this; noted for that bead, not a defect of this PR.
- **`mkdir_one` raises `FileExistsError` when the directory exists**
  (`primitives.py:124-126`): retrying an op left in `intent` after a
  mid-mkdir crash would re-raise. This is the pre-existing library-move
  semantics (unchanged by the diff), and a crashed op is repaired by
  recovery (`recover_move`), not retried, per the §6.2 table — the batch
  stop rules leave it to recovery.
- **The parked row shares the `path_key` namespace with library rows** —
  folded into F-1 (`organize_music-2yq`) as an edge case (the fix must
  decide how a parked row yields its key to a reappearing library file).
- **`CROSS_DEVICE` is not in the plan §8 table** — pre-existing (flagged as
  F-2 in the `b8p.23` review); it is documented in plan §6.4 "Errors that
  stop the batch" (`WEB_UI_PLAN.md:399`), and the diff does not add it.
