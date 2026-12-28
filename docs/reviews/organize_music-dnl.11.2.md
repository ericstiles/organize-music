# Review: Batch runner part 2 — `run_batch` with stop and cancel rules (dnl.10.2)

Paired review of `organize_music-dnl.10.2` (part 2 of 4 of the batch runner,
catalogue id P4-4-R). Review target is ONLY the diff of PR #171
(`gh pr diff 171`; branch `bd/organize_music-dnl.10.2`, rebase-merged as
`29fc7dc`, 2026-12-28): two new files,
`src/organize_music/ops/batch_runner.py` (199 lines) and
`tests/ops/test_batch_runner.py` (695 lines). Both read line by line, at the
merge-commit state (later PRs changed `batch_runner.py` — part 3's art gate
in `a24927a` — the test file is byte-identical since the merge).

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch `dnl.4`,
`dnl.6`, `dnl.8` and `dnl.11.1` recorded).

## Verdict

**APPROVE WITH FINDINGS.** The diff matches the dnl.10.2 spec sentence for
sentence (both quoted API signatures exact, every stop/cancel rule and the
counter/state update as planned), and the tests were written first (the PR
body pastes the RED run). One finding:

- **F-1 (P3, non-blocking — tracked by `organize_music-dnl.10.3`, closed by
  merged PR #173)** — the PR shipped with no batch-level crash-matrix test
  (FaultyFs before/after each fs call, `recover_all`, `assert_consistent`);
  its fault-injection tests assert the post-fault DB state but never run
  recovery. The batch crash matrix was already in dnl.10.3's planned scope
  (bead title: "art-unit rule and crash matrix") and merged in PR #173; its
  `three-audio` shape is exactly this part's audio-only path, and 71d (PR
  #174) added the purged shapes.

## What the diff does

- `BatchResult` (`batch_runner.py:42-60`): frozen dataclass, exactly the
  spec's five fields; docstring defines the counting semantics (partial
  units count in `failed`; `stopped_by` is the stopping code or `None`).
- `run_batch` (`:63-131`): unknown batch raises `LookupError` (`:69-71`); an
  already settled batch is a no-op preserving the counters (`:72-74`); the
  batch is set `running` and committed (`:75-76`); planned ops are grouped
  by `unit_seq` (`:77`, `_planned_units` `:134-144`); the unit loop
  (`:84-120`): cancel checked between units (`:85-91`, marks the current and
  all remaining planned ops `skipped` and reports progress), each step run
  through `_run_step` (`:94-95`, `:153-175`), a PERMISSION streak
  (`:98,102`) feeding `_stop_decision` (`:178-189`, skip the unit's
  remaining steps `:103-105`), progress reported (`:106`), the unit counted
  `succeeded` / `partial`+`failed` / `failed` (`:107-115`), a stop marks the
  rest of the batch `skipped` and breaks (`:116-120`); the terminal state is
  selected (`:121-128`) and written with the counters and `finished_at`
  (`:129-131`, `_settle` `:192-199`).
- `_skip_ops` (`:147-151`): one durable state-table-validated
  `planned → skipped` transition per remaining op.
- `_run_step` (`:153-175`): runs `run_move(op, opctx)` (`:163`); on a raise
  it maps `OSError` through `from_oserror`, `DestinationExists` as
  `COLLISION`, `UnsupportedPlatform` as `UNSUPPORTED_PLATFORM` (`:164-169`),
  then re-reads the op — a terminal op after a raise counts its own state
  (`:172-174`), a non-terminal op is left durable for startup recovery
  (`:175`, the contract `web/rename_confirm` relies on).
- Test file: `BatchEnv` (`:64-145`, library + migrated DB + one planned move
  op per unit + queued batch job), five fault-injecting `RealFs` wrappers
  (`:157-300`), 15 tests (`:308-695`).

## Mapping (spec item → code → status)

Sources compared: dnl.10.2 "What to do" (the plan sections quoted in the
bead), plan §6.4 (`WEB_UI_PLAN.md:393-399`), `errors.py` `STOPS_BATCH`
(`:64-71`) and `USER_MESSAGE` (`:73-84`), `ops/states.py` `ALLOWED`
(`:19-31`).

| Contract item | Code | Status |
|---|---|---|
| `BatchResult` frozen dataclass: `succeeded`, `failed`, `skipped`, `partial`, `stopped_by` | `:42-60`, fields exact, `@dataclass(frozen=True)` | match |
| `def run_batch(batch_id: int, opctx: OpContext, job: JobContext) -> BatchResult` | `:63`, signature exact | match |
| "For each unit in unit_seq order" | `:77-84`; `_planned_units` `:136-138` `ORDER BY unit_seq, step_seq` + `groupby` | match |
| "if `job.cancelled()`, mark the remaining planned ops skipped and the batch cancelled" | `:85-91` (checked between units; `skipped = total - index + 1` includes the current unit's ops, `_skip_ops` `:89`), state `:121-122` | match |
| "run each step's op via `run_move`" | `:163` inside `_run_step` | match |
| "per-unit errors (PRECONDITION_FAILED, COLLISION, UNSUPPORTED_FORMAT) are recorded and the run continues" | none of the three is in `STOPS_BATCH` (`errors.py:64-71`); `_stop_decision` `:187-189` returns `None` for them; the unit is counted and the loop continues | match |
| "STOPS_BATCH codes, or 3 consecutive PERMISSION errors, mark the remaining skipped and the batch stopped" | `:116-120` (skip remaining units), `:123-124` (state `stopped`); `_stop_decision` `:185-186` (streak+1 ≥ 3); streak reset on a committed step `:98` and on any non-PERMISSION failure `:102`; `PERMISSION` deliberately not in `STOPS_BATCH` (`errors.py:7-8`) | match |
| "Update the batches counters and state (completed, completed_with_errors, stopped, cancelled)" | `:121-131` state selection; `_settle` `:194-198` writes `state`, `total`, `succeeded`, `failed`, `skipped`, `finished_at` (all four states are valid `batches.state` CHECK values, `0001_initial.sql:69-70`) | match |
| "Treat every unit as an audio unit here; the art-unit rule comes in dnl.10.3" | no art handling in the merge-state file; module docstring `:13-14`; the art gate landed later in dnl.10.3 (`a24927a`) | match |
| "new file, at most 200 lines" | 199 lines in the merge state | match |

## Checklist (every item answered, with evidence)

1. **Compare the code with the plan sections quoted in dnl.10.2, line by
   line.** [x] All ten spec sentences mapped in the table above; every one
   matches (both API signatures are character-exact). Beyond the quoted
   spec, the diff adds a settled-batch no-op guard (`:72-74`) and the
   `LookupError` for an unknown id (`:70-71`) — consistent with the plan's
   resumable-batch semantics and covered by tests `:610`, `:616`. No
   rewrite needed.
2. **Every state transition this part adds has a crash-matrix test
   (FaultyFs before and after each fs call), followed by recovery and
   assert_consistent; "not applicable" if no disk changes.** [x] — finding
   **F-1**. The runner itself makes no fs calls (every disk change goes
   through `run_move`, reviewed in dnl.11.1); its own transitions — the
   batch state machine and `planned → skipped` — are sqlite writes,
   atomic under commit and state-table-validated
   (`oplog_repo.transition` raises `IllegalTransition` and writes nothing,
   `oplog_repo.py:143-147`). The PR's five fault-injection tests (EIO,
   EACCES, ENOSPC, DestinationExists, UnsupportedPlatform) assert the
   post-fault DB state — the failed op left `intent` for startup recovery,
   the rest `skipped`, the batch `stopped`/`cancelled` — but never run
   recovery and never call `assert_consistent`. The full batch-level crash
   matrix (FaultyFs before and after every fs call of `run_batch`,
   `recover_all`, `assert_consistent`, idempotent second pass) shipped with
   dnl.10.3 in PR #173 (`tests/ops/test_batch_runner_crash.py`); its
   `three-audio` shape is this part's audio-only path, and 71d (PR #174)
   added the purged shapes and the purge-aware invariants. Coverage gap,
   not behavior: no torn-disk state comes from the runner's own writes.
3. **No path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run; **18 passed**
   together with `tests/ops/test_batch_runner.py`). Hand search of the diff's
   added lines for `rename|replace|unlink|remove|rmtree|move|delete`: every
   hit is docstring prose, the `run_move` import and call
   (`batch_runner.py:28`, `:163`), `kind="move"` / `create_batch("rename", …)`
   strings, or the test fixtures' `RealFs` wrappers that only call
   `super()` against pytest `tmp_path` trees. Zero new filesystem-mutation
   calls in `src/`; the move op's safety nets (no-replace rename,
   collision checks, preconditions) are unchanged since dnl.11.1.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before
   the first disk change.** [x] File preconditions are delegated to
   `run_move._planned` (`move.py:72-88`: source stat re-check plus the row's
   `status`/`row_version` before the op may enter `intent`, i.e. before the
   first disk change — verified in dnl.11.1 item 4, unchanged by this
   diff); this part performs no file changes at all. Its own first disk
   change is a DB write — `batches → 'running'` (`:75-76`), guarded by the
   settled-state read (`:69-74`), and every op transition passes the state
   table (`oplog_repo.py:144-147`).
5. **Errors are explicit with the documented codes; no bare except, no
   `except: pass`.** [x] The diff contains exactly three `except` clauses,
   all in `_run_step` (`:164-169`): `OSError` → `from_oserror(exc).code`
   (the documented errno map), `DestinationExists` → `COLLISION`,
   `UnsupportedPlatform` → `UNSUPPORTED_PLATFORM` (plan §8 table,
   `errors.py:40-84`); nothing is swallowed. No bare `except`, no
   `except: pass` in either file (the test file's only "except" is the
   test name at `:578`). An uncaught non-mapped raise propagates to the job
   worker, which fails the job with the mapped error and rolls back to the
   last checkpoint (`worker.py:168-171`, `fail_job`) — see
   "Considered and not filed".
6. **Tests were written first and cover the failure cases listed in
   dnl.10.2.** [x] The PR body pastes the RED run (collection error:
   `ModuleNotFoundError: No module named 'organize_music.ops.batch_runner'`
   — the module did not exist before the tests) and a first-draft bug
   caught before any commit (a failed op was counted as committed). All
   four spec-listed TDD cases are present: a 5-unit batch with one
   collision → `completed_with_errors`, 4 committed (`:334`); IO_ERROR on
   unit 2 (FaultyFs-style wrapper raising `OSError(EIO)`) → `stopped`,
   units 3-5 skipped and nothing touched for them (`:384`); cancel after
   unit 1 → `cancelled` (`:442`); 3 consecutive PERMISSION errors →
   `stopped` (`:478`). Beyond the spec: streak reset on a success
   (`:504`), OUT_OF_SPACE stops (`:416`, parametrized), DestinationExists
   recorded as a per-unit collision and the run continues (`:533`),
   UNSUPPORTED_PLATFORM stops (`:554`), an exception after a terminal op
   counts the op's own state (`:578`), unknown batch raises (`:610`),
   settled batch is a no-op (`:616`), partial multi-step unit (`:632`),
   empty batch completes (`:681`). This run: **18 passed**
   (test_no_unsafe_calls + test_batch_runner); the test file is
   byte-identical to the PR's merged state.
7. **New files are 200 lines or fewer, signatures typed, no dead code.**
   [x] `batch_runner.py` is 199 lines in the PR state — at `new_max` 200
   (the file-limit glob `src/**/*.py`, `AGENTS_LOCAL.md` File limit);
   `scripts/check_repo_rules.py` exits 0 (this run). The 695-line test file
   is outside that glob (same treatment as the 304-line test file in
   dnl.11.1 and the 580-line one in dnl.8). Every new signature is typed
   (`batch_runner.py:43,63,134,147,153,178,192`; every test function
   annotated); the `_SETTLED` constant (`:39`) is live — all five states it
   names are valid `batches.state` CHECK values (`0001_initial.sql:69-70`).
   The one uncovered line (PR body: 99% coverage) is the documented
   defensive no-op at `:107-108` — see "Considered and not filed".

## Quality gate

This run (repo at `origin/main` `aaa1883` + this review's doc):
`ruff check .` → All checks passed; `ruff format --check .` → 253 files
already formatted; `pytest -q` → **1197 passed, 2 skipped, 5 warnings** (26.8s);
`tests/test_no_unsafe_calls.py` + `tests/ops/test_batch_runner.py` →
**18 passed**; `scripts/check_repo_rules.py` → exit 0. (PR #171 reported
1166 passed, 2 skipped at merge time; the difference is the merges since.)

## Findings

**F-1 (P3, non-blocking — tracked by `organize_music-dnl.10.3`, closed by
merged PR #173; the pre-existing dnl.10.3→dnl.10.2 edge was converted from
`blocks` to `discovered-from`, both closed, no gate impact).** PR #171's own
test file has no crash-matrix test: its five fault-injection tests stop at
asserting the post-fault DB state (the failed op left active for startup
recovery, the rest `skipped`, the batch settled) and never run
`recover_all` / `assert_consistent`, so the batch-level crash behaviour the
checklist asks for was not proven in this PR. The gap is coverage, not
behavior: the runner performs no fs calls of its own (its transitions are
sqlite writes, atomic under commit), and the op-level crash matrix for the
move it drives predates it. It was closed the day after the merge, inside
dnl.10.3's planned scope (its title names the crash matrix):
`tests/ops/test_batch_runner_crash.py` (PR #173) sweeps FaultyFs before and
after every fs call of `run_batch`, runs `recover_all` on a fresh engine,
asserts consistency and an idempotent second pass — its `three-audio`
shape is exactly this part's audio-only path — and 71d (PR #174) added the
purged shapes with purge-aware invariants.

## Considered and not filed

- **An unmapped raise from `run_move` propagates through `run_batch`:** the
  worker catches it (`worker.py:168`), `fail_job` fails the job with the
  mapped error, and the batch row stays `running` (not in `_SETTLED`, so
  re-runnable) with its ops `planned` (the failure happens in `_planned`,
  before any disk change, so nothing is left in flight). No data-loss
  risk; planners validate destinations before ops exist. This is the
  pre-existing move-op behavior recorded in dnl.11.1 (library targets
  "still raise as before"), and the worker's checkpoint/fail path is the
  job system's concern, not this diff's.
- **The defensive no-op at `:107-108`** ("a unit always has at least one
  op" — impossible by construction from `groupby`) is the PR body's single
  uncovered line. It is documented, flagged in the PR body, and guards
  against miscounting if `_planned_units` ever returned an empty group;
  not dead code in the harmful sense.
- **The PERMISSION streak persists across units** (`:83`, reset only on a
  committed step `:98` or a non-PERMISSION failure `:102`). The plan says
  "three consecutive PERMISSION errors" (errors, not units), so step-level
  is the faithful reading; the merged file has single-step units only, so
  both readings coincide until multi-step units land (P5-6 retag).
- **The settled check is a read-then-act without a row_version guard**
  (`:69-76`). Safe under the single-writer job model (one write connection,
  one worker thread) — the same assumption dnl.11.1 accepted for the move
  op.
- **The 695-line test file** — outside the `src/**/*.py` file-limit glob;
  consistent with the house treatment of large test files.
