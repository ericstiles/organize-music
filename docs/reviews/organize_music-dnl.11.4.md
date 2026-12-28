# Review: Batch runner part 4 — batch handler with PREVIEW_STALE check (dnl.10.4)

Paired review of `organize_music-dnl.10.4` (part 4 of 4 of the batch runner,
catalogue id P4-4). Review target is ONLY the diff of PR #172
(`gh pr diff 172`; branch `bd/organize_music-dnl.10.4`, two commits
`08f611d` and `5e7a1d8`, merged into `main` on 2026-12-28): four files — one
new `src` file `src/organize_music/ops/batch_handler.py` (196 lines) and a
change to `src/organize_music/web/app.py` (+3: import, handler registration,
docstring), plus one new test file `tests/ops/test_batch_handler.py` (392
lines, 10 test items) and a new test in `tests/web/test_app_lifespan.py`
(+13 lines). The `src` files were read line by line at the merge state
(`origin/main`); the diff (649 lines) was grepped per item 3 below.

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch `dnl.4`,
`dnl.6`, `dnl.8`, `dnl.11.1`, `dnl.11.2` and `dnl.11.3` recorded).

The implementation PR already went through one automated review pass:
`organize_music-pf5` (merged with PR #172 before its merge, commit
`5e7a1d8`) made the no-library test host-independent by parametrising
`library_mount_is_mount_point`. The state reviewed here is the merged state,
fix included.

## Verdict

**APPROVE.** No findings. The diff matches the dnl.10.4 spec sentence for
sentence: new 196-line `batch_handler.py` with the exact planned signature,
registered as `'batch'` on the single job worker; the handler loads the
draft from `drafts.db` by the job's draft id, re-checks every
`expect_row_version` (any mismatch, or a missing `files` row, fails the job
with `PREVIEW_STALE` and writes nothing, keeping the draft for re-preview),
consumes the draft, copies the batch and its planned ops into `library.db`
in one transaction, and calls the existing `run_batch`. The tests were
written first (the PR body pastes the RED run: a collection error for
`test_batch_handler.py` and one failed lifespan test). Item 2 (crash
matrix) is **not applicable**: this part performs no disk changes — its own
transitions are sqlite-only, and its only fs call path is `run_batch`
(parts 1–3, whose crash matrix is in `tests/ops/test_batch_runner*.py`,
reviewed in `dnl.11.2`/`dnl.11.3` and extended by `71d`). No finding
needed a test; none was filed.

## What the diff does

- `src/organize_music/ops/batch_handler.py` (new, 196 lines):
  - `_Draft` (`:36-44`): frozen dataclass — the draft batch row's
    `kind`/`description`/`request_json` plus its planned ops as
    `sqlite3.Row`s in `unit_seq, step_seq` order.
  - `batch_handler` (`:47-83`): the handler. Order of operations:
    1. mount gate — `unmounted_mount_point(config.library_mount,
       config.library_mount_is_mount_point)` (`:51`, from
       `mount.py:28-36`, `declared and not os.path.ismount(mount)`)
       fails the whole job with `LIBRARY_NOT_MOUNTED`;
    2. config gate — no library configured → `INTERNAL` (`:56-58`);
    3. `draft_id = ctx.job.batch_id`; `None` → `INTERNAL` (`:59-61`);
    4. open `state_dir/drafts.db` (`drafts_db.open_drafts`, `:62`);
       `_load_draft` (`:91-113`) reads the draft batch row and all its
       planned ops (a missing `batches` table — the scratch file predates
       the web draft module — means a missing draft); a missing draft →
       `INTERNAL` (`:64-66`);
    5. `_stale_file_ids(ctx.conn, draft.ops)` (`:116-125`) re-checks every
       op's `expect_row_version` against `library.db` (a missing `files`
       row is stale); any stale → `_fail(PREVIEW_STALE, …)` with the
       count, **before any write**, and the draft survives (`:67-74`);
    6. `_delete_draft(dconn, draft_id)` (`:128-132`) consumes the draft in
       one committed transaction (`:75-79`);
    7. `_copy_batch(ctx.conn, draft)` (`:135-164`);
       `_op_context(...)` (`:167-177`); `run_batch(lib_batch_id, opctx, ctx)`
       (`:80-82`); `_job_result(...)` (`:180-196`).
  - `_fail` (`:86-88`): a failed job with a PLAN §8 code.
  - `_copy_batch` (`:135-164`): explicit `BEGIN` (`:143`); inserts the
    batch as `'confirmed'` (`:145-150`) and `executemany`-inserts every op
    as `'planned'`, `expect_*` and `params_json` verbatim — the SELECT's
    column order in `_load_draft` (`:107-112`) matches the INSERT's
    placeholder order (`:151-158`); `commit` (`:160`);
    `except BaseException: conn.rollback(); raise` (`:161-163`) — no
    half-copied batch.
  - `_op_context` (`:167-177`): builds the PLAN §6.2 environment
    `OpContext` (`root`, `work_dir`, `purge_dir`, `RealFs()`,
    `OplogRepo(conn, mirror=make_mirror(...), clock=utcnow)`, `conn`,
    `clock`) for `run_batch`. Both `RealFs()` and `make_mirror` are pure
    constructors — `make_mirror` (mirror.py:33-42) returns a closure; the
    mirror's `append`/`mkdir`/`fsync` run later, inside `run_move`, not in
    this part.
  - `_job_result` (`:180-196`): reads the settled batch state and maps the
    `BatchResult` counters onto the job: `succeeded` with the counters in
    `result_json`, `cancelled` when the batch was cancelled.
- `src/organize_music/web/app.py`: imports `batch_handler` (`:30`),
  registers it on the single job worker (`:71`), and updates the docstring
  ("batch arrives in Phase 4" is now done; `(P2-12, P3-4, P4-4)`).
- `tests/ops/test_batch_handler.py` (new, 392 lines): `_make_draft`
  (`:48-102`) builds a draft batch in `drafts.db` with one planned move op
  per unit, capturing each op's `expect_*` from the `files` rows "the way a
  preview would"; `HandlerEnv` (`:105-175`) builds a migrated library of N
  audio files plus the draft and a queued `'batch'` job carrying the draft
  id (its write connection uses `PRAGMA foreign_keys=OFF` — the job row's
  `batch_id` carries a drafts.db id with no `library.batches` counterpart
  yet; see the PR body's note for dnl.14). Tests:
  - stale `row_version` → `failed`/`PREVIEW_STALE`, nothing copied, no
    `files` row touched, draft kept (`:183-200`);
  - missing `files` row → same (`:201-218`);
  - fresh draft with a **fake** `run_batch` (monkeypatched) → the copy is
    committed *before* `run_batch` runs (batch `'confirmed'`, all ops
    `'planned'`, same connection and root), job `succeeded` (`:220-256`);
  - end-to-end through the **real** `JobWorker` (the registration path; the
    env's connection is closed first — the worker owns the only write
    connection, PLAN §6.4 "One writer", `_run_via_worker` `:257-278`) →
    batch `completed` 5/5, ops `committed`, files moved on disk, job
    `succeeded` with counters and `(progress_done, progress_total) ==
    (5, 5)` (`:279-307`);
  - cancel requested before the run → batch and job `cancelled`, all ops
    `skipped` (`:308-327`);
  - guards: missing draft → `INTERNAL`, nothing written (`:328-339`);
    job without a draft id → `INTERNAL`, draft never even loaded
    (`:340-351`); unmounted declared library → `LIBRARY_NOT_MOUNTED`, draft
    not consumed (`:352-366`); no library configured → `INTERNAL`,
    parametrised over the mount flag so it is host-independent
    (`:367-392`; the parametrisation is the `pf5` fix).
- `tests/web/test_app_lifespan.py`: `test_app_registers_scan_hash_and_batch_handlers`
  asserts `set(worker._handlers) == {"scan", "hash", "batch"}`.

## Item 1 — line-by-line plan compare

Spec sentences from `organize_music-dnl.10.4` ("What to do"), quoted in
full, against the merged code (line numbers of `batch_handler.py` at
`origin/main`):

| # | Spec sentence | Code | Match |
|---|---|---|---|
| S1 | "Create src/organize_music/ops/batch_handler.py (new file, at most 200 lines) with def batch_handler(ctx: JobContext, config: Config) -> JobResult" | new file, 196 lines (≤ 200); `batch_handler` at `:47` with exactly that signature | yes |
| S2 | "and register it as job handler 'batch'" | `web/app.py:71` `"batch": lambda ctx: batch_handler(ctx, config)` on the worker; the lifespan test asserts the handler set | yes |
| S3 | "The handler loads the draft from drafts.db by the job's draft_id" | `draft_id = ctx.job.batch_id` (`:59`); `drafts_db.open_drafts(config.state_dir / drafts_db.NAME)` (`:62`); `_load_draft` (`:91-113`) — batch row + ops in unit order; missing table/file/row → `None` → `INTERNAL` (`:64-66`) | yes |
| S4 | "re-checks every expect_row_version (mismatch -> job failed PREVIEW_STALE, nothing written)" | `_stale_file_ids` (`:116-125`) — per op, `files.row_version` vs `expect_row_version`, a missing row is stale; `if stale: return _fail(ErrorCode.PREVIEW_STALE, …)` (`:67-74`) before any write; the draft is kept on this path (test asserts `draft_row() is not None`) | yes |
| S5 | "writes the batch and planned ops in one transaction" | `_copy_batch` (`:135-164`): explicit `BEGIN` → batch `'confirmed'` + ops `'planned'` → `commit`; `except BaseException: rollback; raise`; the fake-`run_batch` test proves the copy is committed when `run_batch` is called | yes |
| S6 | "then calls run_batch from ops/batch_runner.py" | `run_batch(lib_batch_id, opctx, ctx)` (`:82`); `_op_context` (`:167-177`) builds the PLAN §6.2 environment; `_job_result` (`:180-196`) maps the settled batch onto the job (`succeeded` with counters, `cancelled` when cancelled — PLAN §6.4 "Cancel") | yes |

Plan §6.4 "Preview then confirm" (`docs/WEB_UI_PLAN.md`, quoted in the
dnl.10 DESIGN) agrees sentence for sentence: "Confirm enqueues a `batch`
job with the draft id" (test: `repo.enqueue("batch", self.draft_id)`);
"The job first re-checks every `expect_row_version` against `library.db`"
(the mount/config/draft-id gates that precede it are **read-only**
predicates — `unmounted_mount_point` stats nothing but the mount point,
`config.library is None` reads config, `ctx.job.batch_id` reads the job
row — so the re-check is the job's first *write*-gating step, and per
§6.4 "Startup" "every mutation … waits with `LIBRARY_NOT_MOUNTED`", so
gating the whole mutating job on the mount before the re-check is the
planned behaviour, not a reordering); "If any differs, the job fails with
`PREVIEW_STALE`, nothing is written, and the UI offers to re-preview" (the
draft survives); "Otherwise it writes the batch and its `planned`
operations in one transaction and runs them" (S5/S6 above). The parent
dnl.10 handler sentence ("The handler loads the draft … then calls
run_batch") is the same six facts. **All match; no rewrite needed.**

## Item 2 — crash matrix

**Not applicable: this part does no disk changes.** The handler's own state
transitions are sqlite-only:

- consuming the draft is one committed transaction in `drafts.db`
  (`_delete_draft`, `:128-132`);
- copying the batch is one explicit transaction in `library.db`
  (`_copy_batch`, `:143-163`), rolled back on any exception.

`FaultyFs` faults filesystem calls; this part performs none. `RealFs()`
and the mirror closure are *constructed* here (`:173-174`) but *invoked*
only inside `run_move`/`run_batch` (parts 1–3), whose crash matrix sweeps
`FaultyFs` before and after every fs call with `recover_all` +
`assert_consistent` (`tests/ops/test_batch_runner_crash.py`, reviewed in
`dnl.11.2`/`dnl.11.3` and extended by `71d`, PR #174). The one window that
spans the two scratch/library files — the draft deleted, the copy not yet
committed — is deliberate and documented (module docstring `:8-9`, comment
`:75-76`): a crash there loses the draft but changes nothing in the
library, the same choice the rename tracer's confirm makes; the user
re-previews. Nothing further to file.

## Item 3 — no path can replace or delete a library file

- `tests/test_no_unsafe_calls.py`: **3 passed** this run (16 passed with
  the part's two test files). Its whole-`src` grep for
  `os.rename/os.replace/os.remove/os.unlink/shutil.move/shutil.rmtree` and
  `Path.rename/replace/unlink` (two reviewed exceptions, neither touched by
  this diff) is clean, so the new file introduces no raw mutation call.
- Hand grep of the 649-line diff for
  `rename|replace|unlink|remove|rmtree|shutil|.move(`: zero fs-mutation
  calls in the `src` files — the only hits are the comment "the rename
  tracer's confirm makes the same choice" (`:76`), the batch-**kind string**
  `'rename'` in the test, and `dataclasses.replace` in a test (the stdlib
  dataclass API, not a filesystem call).
- The handler's whole job is to *delegate* file mutation to
  `run_batch` → `run_move`, which parts 1–3 already constrained to the
  fsops primitives with intent/staging/parked tracers (dnl.11.1–11.3).

## Item 4 — preconditions before the first disk change

This part's first disk change is deleting the draft (`:77`), and it is
preceded by the stale check of **every** op (`:67-74`): a missing `files`
row or a changed `row_version` fails the job with `PREVIEW_STALE` before
anything is written. The full precondition tuple (path presence, size,
`mtime_ns`, `row_version`) is re-checked **per op, before that op's first
disk change**, by `run_move._planned` (`move.py:72-88`: `os.stat` of the
source, size + `mtime_ns` against `expect_*`, then `files.status ==
'present'` and `row_version` against `expect_row_version` →
`PRECONDITION_FAILED` with no disk change). The copy stores every
`expect_*` and `params_json` verbatim (`:153-158`), so the re-check at
execution time compares against the preview's values. Preconditions are
therefore enforced at both the batch boundary (row_version, `PREVIEW_STALE`)
and the op boundary (full tuple, `PRECONDITION_FAILED`) — before any disk
change. **ok.**

## Item 5 — explicit errors, no bare except / except: pass

- The handler emits exactly the PLAN §8 codes: `LIBRARY_NOT_MOUNTED` (503),
  `INTERNAL` (500), `PREVIEW_STALE` (409) — all present in
  `errors.py` with status and user message.
- The only `except` in the `src` files is `_copy_batch`'s
  `except BaseException: conn.rollback(); raise` (`:161-163`): it re-raises
  after rolling the transaction back — not a bare `except`, not
  `except: pass`.
- The test files contain no `except` blocks at all.
- If anything does escape (e.g. a sqlite failure), the worker's
  `_run_job` catches it and `fail_job` (`jobs/fail.py:22-33`) rolls back
  the open transaction and finishes the job with `IO_ERROR` (OSError) or
  `INTERNAL` — both documented codes, logged with the exception type.
  **ok.**

## Item 6 — tests written first, covering the spec's failure cases

The PR body pastes the RED run (before `batch_handler.py` existed):
`pytest tests/ops/test_batch_handler.py tests/web/test_app_lifespan.py`
→ `Interrupted: 1 error during collection`, and
`test_app_registers_scan_hash_and_batch_handlers` → `1 failed, 2 passed`;
green after implementation (12/12 at the time; 16 in this run with the
`pf5` parametrisation added to the existing no-library test). All three
failure cases the spec lists to write first are present:
stale `expect_row_version` → `PREVIEW_STALE` and nothing written
(`:183`); fresh draft → one committed transaction and `run_batch` called
(fake `run_batch`, `:220`); handler registered under `'batch'`
(lifespan test). Beyond the spec: missing `files` row, end-to-end through
the real worker, cancel, missing draft, missing draft id, unmounted
library, no library (both mount-flag settings). This run: **16 passed**
(3 no-unsafe + 10 handler + 3 lifespan). **ok.**

## Item 7 — file size, typing, dead code

- `batch_handler.py`: 196 lines ≤ `new_max` 200 (file limit
  `src/**/*.py`); `check_repo_rules`/the quality gate are green.
- All 8 module-level signatures carry full type hints
  (`_Draft` fields included).
- No dead code: `_fail`, `_load_draft`, `_stale_file_ids`, `_delete_draft`,
  `_copy_batch`, `_op_context`, `_job_result` are each called only from
  `batch_handler`; the public surface is `batch_handler` (`__all__`).
- `tests/ops/test_batch_handler.py` is 392 lines — outside the `src/**`
  glob, so not size-gated (same treatment as `dnl.11.2`'s 695-line test
  file). **ok.**

## Notes (considered, not filed)

- **`_job_result` dereferences the batch row unconditionally**
  (`:186`, `fetchone()[0]`). The row is guaranteed by the committed insert
  in `_copy_batch` on the same connection, and `run_batch` (part 2) only
  updates batch state/counters — it never deletes the batch row (the
  state-table-validated `transition` reviewed in `dnl.11.2`). If that
  invariant ever broke, the `AttributeError` would surface as `INTERNAL`
  through `fail_job` — a safe failure with no data risk. Not a finding.
- **The draft-delete / copy window** (see item 2) is a deliberate,
  documented, safe loss, matching the rename tracer's confirm. Not a
  finding.
- **`_stale_file_ids` issues one `SELECT` per op** (`:119-122`) — an
  N+1 that a single `IN (?)` query could replace (cf. `batch_art._file_kinds`,
  which batches the same way). At plan-scale batches (hundreds of units,
  one small indexed lookup each on the same connection) this is
  milliseconds; a style observation, not filed.
- **The PR body's "Note for the dnl.14 confirm route"** — the `jobs.batch_id`
  column's FK to `library.batches` versus drafts.db draft ids — is recorded
  there for `organize_music-dnl.14` to account for when it enqueues batch
  jobs; the tests use `foreign_keys=OFF` on the job-row connection for
  exactly this reason. Out of scope here.

## Verdict

**APPROVE — no findings.** Every spec sentence of `dnl.10.4` maps 1:1 to
the merged code; the part performs no disk changes of its own (item 2 not
applicable); it introduces no unsafe fs call (item 3); preconditions are
checked before the first disk change at both the batch and op boundary
(item 4); errors are explicit with documented codes (item 5); the tests
were written first and cover the spec's failure cases (item 6); the new
file is within the limit, fully typed, and free of dead code (item 7).
Quality gate at review time: `ruff check . && ruff format --check . &&
pytest -q` → clean, 1197 passed, 2 skipped. No beads filed from this
review.
