# Review: Batch runner: retag-then-move units (mau.10)

Paired review (catalogue P5-6-R, issue `organize_music-mau.11`) of
`organize_music-mau.10` — the batch runner's retag-then-move unit support.
Per the orchestrator note on the review bead, mau.10 was split into three
slices, merged in order; this review covers the three slice PRs together
against the original mau.10 text, and — per the same note — checks the
three focus areas: (1) the unit precheck / free-space path, (2) edit-draft
acceptance in `batch_handler.py`, (3) the crash-matrix test. No code was
changed here; the write-up is the only commit on the review branch.

Review target: `origin/main` at `2d46073` (branch
`bd/organize_music-mau.11`), i.e. the three consecutive slice commits:

| Slice | Commit | PR | Files |
|---|---|---|---|
| mau.15 (1/3) dispatch steps by kind | `8c0a9e1` | #216 | `ops/step_dispatch.py` (new, 59 lines); `ops/batch_runner.py` 231→206; `tests/ops/test_step_dispatch.py` (new); `tests/ops/test_batch_runner_edit.py` (new) |
| mau.16 (2/3) unit preconditions + free space | `0264531` | #217 | `ops/unit_precheck.py` (new, 85 lines); `ops/batch_runner.py` 206→221 (+15); `tests/ops/test_unit_precheck.py` (new); two tests added to `test_batch_runner_edit.py`; two pre-existing tests in `tests/ops/test_batch_runner.py` adapted (documented in the PR body) |
| mau.17 (3/3) edit drafts + crash matrix | `2d46073` | #218 | `ops/batch_handler.py` 203→214 (+11); `tests/ops/test_batch_handler_edit.py` (new); `tests/ops/test_batch_runner_edit_crash.py` (new) |

Combined range `8c0a9e1^..2d46073`: 10 files, +1827/−49; the `src/` diff
is 292 lines, all read line by line, plus the two op modules they call
(`ops/move.py`, `ops/retag.py`, unchanged by the range) and the guards.

## Verdict

**APPROVE WITH FINDINGS.** The three slices deliver the mau.10 contract
(dispatch by kind, unit-level preconditions and free space before the
first disk change, partial units, `kind='edit'` draft acceptance, crash
matrix) and match plan §6.4 (Units, `WEB_UI_PLAN.md:391-395`) line by
line, with the two necessary interpretations documented in the code. No
safety findings: the new `src/` lines make no filesystem mutation call at
all, the guard suite passes, and the edit path's crash matrix leaves the
library consistent at rest after every injected crash. One P3 finding
(filed below, non-blocking): the three-comparison precondition check now
exists in three copies. Nothing here blocks the rest of Phase 5
(`organize_music-mau.14`, the end-of-phase review).

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in `organize_music-mau.10` and compare
   the code line by line.** [x] The mau.10 spec quotes PLAN §6.4
   (`docs/WEB_UI_PLAN.md`); the Units bullet is `:391-395`, preview-then
   confirm `:384-390`, the stop list `:399-402`. Mapping (spec/plan item →
   code → status):

   | Spec item (mau.10) | Code | Status |
   |---|---|---|
   | "dispatch each step by kind (retag -> run_retag, move -> run_move)" | `step_dispatch.run_step:43-45` (call-time dict lookup, `:47` invokes the runner; unknown kind → `ValueError` `:44-45`) | match |
   | "before the first step of a unit run all preconditions and the free-space check for every step of the unit (§6.4 Units)" | `unit_precheck.precheck_unit:50-62` (first-step precondition `:50-51`; one `require_free` per unit at the largest step size `:56`), called from `batch_runner.run_batch:113` before the step loop `:129` | match — with the two documented interpretations below |
   | "if retag committed and the following move fails, mark the unit partial (BatchResult.partial) and continue" | `batch_runner:136-141` (a failed non-stopping step ends the unit), `:148-150` (`committed > 0` → `partial` + `failed`), counters into the batch row `:166-169` | match; pinned by `test_batch_runner_edit.py:255-292` |
   | "Draft loading accepts kind 'edit' drafts" | `batch_handler.py` copies any kind verbatim; the kind is CHECKed at the schema, where `'edit'` is admitted (`db/migrations/0001_initial.sql:68`, `web/drafts.py:38`); the real acceptance gap — every op's `expect_row_version` compared to the current row false-staled the post-retag move step — is fixed in `_stale_file_ids:121-141` (each unit's first step only) | match — PR #218's RED output proves the gap was real and is now pinned |

   Documented interpretations (recorded, not deviations):

   - `unit_precheck.py:11-15`: a later step's `expect_*` describes the
     state the *earlier* steps of the same unit produce (a move after a
     retag expects the post-retag size, mtime and row version), so it
     cannot be verified before the unit starts; that step's own runner
     rechecks it right before it acts, as it always has
     (`retag.py:89`, `move.py:83-93`). "All preconditions … run before
     its first disk change" is therefore implemented as: the first
     step's precondition now, each later step's at its own action time.
   - The same reasoning at confirm time: plan `:388-389` ("the job first
     re-checks every `expect_row_version`") is read as "every unit's
     first step" (`batch_handler.py:124-128`); PR #218's RED paste shows
     the literal reading rejects every genuine edit draft with
     `PREVIEW_STALE`.
   - Collision checks: plan §6.4 names them among the unit's pre-run
     checks; in this codebase they run in the move step's own
     `_planned` (the dst-free checks, `move.py:113-116`) before that
     step's rename, with the no-replace rename primitive as the final
     guard — a unit's retag-committed-then-collision outcome is exactly
     the plan's `partial` case (`:393-395`), so nothing is checked later
     than the plan's stop rules allow.

2. **Every state transition has a crash-matrix test (FaultyFs before and
   after each fs call) followed by recovery and assert_consistent, where
   the module performs disk changes.** [x, with evidence per module]
   `step_dispatch.py` performs no disk change itself (it drives the
   already-reviewed `run_retag`/`run_move` state machines and maps
   raised errors; `:46-59`) — N/A. `unit_precheck.py` writes nothing to
   disk or DB — pinned by `test_unit_precheck.py:284-301` (full snapshot
   equality of files/operations/bytes/mtrees/trees plus an empty oplog
   mirror) — N/A. `batch_handler.py`'s transitions are DB-only (stale
   gate, draft delete, one-transaction copy) — N/A (house precedent,
   dnl.11.2). The edit path *does* perform disk changes, through the
   retag/move runners, and the new matrix
   `tests/ops/test_batch_runner_edit_crash.py:290-355` follows the
   existing house matrix (`test_batch_runner_crash.py`, same helpers,
   same `assert_consistent`): a 2-unit edit batch run against `FaultyFs`
   at every fs call (33 calls × before/after = 66 points per PR #218),
   `recover_all` on a fresh engine with `needs_attention == ()`
   (`:314`), `assert_consistent` at rest (`:315-321`), the restart
   re-run settling the batch (`:324`), no op left non-terminal and none
   left for a human (`:326-333`), each file in one of the three
   consistent shapes — both changes, retag-only with the original path
   recorded, or neither (`:231-287`, all three shapes occur across the
   sweep per PR #218) — `assert_consistent` again, and a no-op second
   recovery pass (`:347-354`). The pre-existing move-batch matrix is
   unchanged and passes (in the focused run below).

3. **No code path can replace or delete a library file:
   `tests/test_no_unsafe_calls.py` passes and you searched the diff
   yourself for rename/replace/unlink/remove/rmtree/move.** [x]
   Guards, this run: `pytest -q tests/test_no_unsafe_calls.py
   tests/test_no_silent_except.py tests/test_file_length.py` → **8
   passed** (the guard rglobs all of `src/organize_music/**/*.py`). Hand
   search of the range's added `src/` lines (`git diff 8c0a9e1^..2d46073
   -- src/ | grep -nE '\b(rename|replace|unlink|remove|rmtree|move|
   shutil)\b'`): every hit is a docstring, a comment, the
   `from organize_music.ops.move import run_move` import, or the
   `run_move` dispatch name — no filesystem mutation call. The new code's
   only `os` call is `os.stat` (read-only, `unit_precheck.py:77`).
   I7 holds.

4. **Preconditions (path, size, mtime_ns, row_version) are checked before
   the first disk change.** [x] Three layers, all fail-closed: the
   confirm-time gate (`batch_handler:67-74`, `PREVIEW_STALE`, first step
   per unit); the unit precheck before the unit's first step
   (`unit_precheck.py:50-85`: `os.stat` of `expect_path`, `st_size`,
   `st_mtime_ns`, row `status='present'` + `row_version`); and each
   step's own recheck right before it acts (`retag.py:89-94` — plus
   free space, format and parked freedom; `move.py:83-93` — plus the
   destination checks). A mismatch at any layer fails the op/unit before
   the disk is touched; the precheck layer writes nothing (item 2
   evidence).

5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The diff adds four `except`
   clauses, all explicit: `step_dispatch.py:48-53`
   (`OSError` → `from_oserror`'s §8 code, `DestinationExists` →
   `COLLISION`, `UnsupportedPlatform` → `UNSUPPORTED_PLATFORM`),
   `unit_precheck.py:57-58` (`AppError` → its code is returned) and
   `:78-79` (`FileNotFoundError` → `False`, fail-closed). Every code the
   new code emits is in the PLAN §8 vocabulary (`errors.py:28-43`).
   `tests/test_no_silent_except.py` → 4 passed (in the 8 above). The
   pre-existing `batch_handler._copy_batch` `except BaseException:
   rollback; raise` (`:177-179`) is cleanup-with-re-raise, not a
   swallow, and is unchanged by the range.

6. **Tests were written first and cover the failure cases listed in
   `organize_music-mau.10` (collision, precondition failed, crash at
   each step).** [x] All five spec tests are present:
   `test_three_file_edit_batch_commits_retag_then_move_per_file`
   (`test_batch_runner_edit.py:219`),
   `test_move_collision_after_committed_retag_marks_unit_partial`
   (`:255`), `test_unit_precondition_failure_before_any_change_is_failed
   _and_untouched` (`:295`),
   `test_out_of_space_before_unit_two_stops_batch_and_skips_rest`
   (`:347`), `test_crash_matrix_over_two_unit_edit_batch`
   (`test_batch_runner_edit_crash.py:290`). The slice-level spec tests
   are present too (`test_step_dispatch.py:107` unknown kind, `:171`
   error mapping one case per mapped exception;
   `test_unit_precheck.py:202/208/234/254/284`;
   `test_batch_handler_edit.py:286/340`). The TDD record: the slice notes
   and PR bodies carry the red→green evidence (mau.15's notes: "tests
   written … and red-confirmed (ImportError)"; PR #218 pastes the RED
   failure of the edit-draft test — the handler's `PREVIEW_STALE`
   "2 of 4 planned ops changed since the preview" — with a handler-level
   diagnosis). Focused run, this session: the seven batch-runner test
   files → **41 passed**.

7. **Files are <= 200 lines, typed signatures, no dead code.** [x]
   `step_dispatch.py` **59** lines (new, under `new_max` 200);
   `unit_precheck.py` **85** (new, under 200); `batch_runner.py`
   231 (slice base) → 206 (slice 1) → 221 (slice 2) — allowed growth is
   `max(10%, 15)` of 231 = 254, so 221 is within limit; `batch_handler.py`
   203 → 214 — allowed 223, within limit (cap 300). Every new function
   is annotated (`run_step:30`, `precheck_unit:37`,
   `_first_step_precondition:65`); all imports in the two new modules are
   used. No dead code introduced: the one defensive branch
   (`batch_runner.py:143-144`) is pre-existing (present in base
   `cd0b018`, not in the range's diff).

## Probes (this run, 2027-01-01)

- **Quality gate** on the review branch at `origin/main` `2d46073`
  (branch `bd/organize_music-mau.11`): `.venv/bin/ruff check .` → "All
  checks passed!"; `.venv/bin/ruff format --check .` → "314 files
  already formatted"; `.venv/bin/pytest -q` → **1484 passed, 2 skipped,
  5 warnings in 55.98s** (matches the slice notes' final count).
- **Focused suites**: `pytest -q tests/ops/test_step_dispatch.py
  tests/ops/test_batch_runner_edit.py tests/ops/test_unit_precheck.py
  tests/ops/test_batch_handler_edit.py
  tests/ops/test_batch_runner_edit_crash.py tests/ops/test_batch_runner.py
  tests/ops/test_batch_runner_crash.py` → **41 passed**.
- **Guards**: `pytest -q tests/test_no_unsafe_calls.py
  tests/test_no_silent_except.py tests/test_file_length.py` → **8
  passed**.
- **Range diff**: `git diff 8c0a9e1^..2d46073 --stat` → 10 files,
  +1827/−49 (see the slice table above).
- **Unsafe-call diff search**: `git diff 8c0a9e1^..2d46073 -- src/ |
  grep -nE '\b(rename|replace|unlink|remove|rmtree|move|shutil)\b'` →
  docstring/comment/import hits only (checklist item 3).
- **File-limit probe** (AGENTS_LOCAL new_max=200 / cap=300, growth
  max(10%, 15) of the size at the slice base): the four `src` files above
  all within limit (checklist item 7).

## Findings

- **F-1 (P3, non-blocking — filed as `organize_music-ugp`):** the
  three-comparison precondition check (file at `expect_path`, `st_size`,
  `st_mtime_ns`, row `status='present'` + `row_version`) exists in three
  copies: inlined in `move._planned` (`move.py:83-93`), the named
  `retag._precondition_holds` (`retag.py:104-114`), and inlined again in
  `unit_precheck._first_step_precondition` for move ops
  (`unit_precheck.py:76-85`). The copies are semantically identical and
  all fail-closed, so there is no live bug; the risk is drift when the
  precondition semantics ever change (three sites). The third copy was
  forced by the slice 2 constraints — the move check is inlined (no
  named function to call) and `move.py` was off-limits to that slice —
  and is honestly documented in `unit_precheck.py:66-73` and in PR #217.
  The clean fix is a shared helper called from all three sites; out of
  scope for the slices, hence filed rather than fixed here.

## Observations (non-blocking; not filed)

- **N-1** Plan-internal inconsistency, pre-existing: §6.4 `:399-402`
  lists `CROSS_DEVICE` among the errors that stop the batch, but the §8
  table `:535-548` has no `CROSS_DEVICE` row and `STOPS_BATCH`
  (`errors.py:64-72`, "the plan §8 table verbatim") therefore excludes
  it — a `CROSS_DEVICE` unit failure (`move.py:124`) records the unit
  and the batch continues. No safety impact (the no-replace rename
  cannot replace a file across devices; the failure is pre-intent,
  nothing touched) — worst case is wasted work on a mis-mounted
  destination. Pre-dates these slices (Phase 1 / Phase 4 code; the
  related `fcj` bead already flagged `CROSS_DEVICE` as a raw string
  outside the §8 vocabulary). Outside the three focus areas, so recorded
  here rather than filed.
- **N-2** `precheck_unit` on an empty `ops` list would raise
  `ValueError` from `max()` (`unit_precheck.py:56`); it is unreachable
  via `run_batch` (units come from DB row grouping and always carry at
  least one op — the defensive branch at `batch_runner.py:143-144`
  acknowledges the empty case). Noted for completeness; the slice spec
  defines the contract for non-empty units.
- **N-3** The unit space check runs against the work volume for *every*
  unit, including move-only units (`unit_precheck.py:56`, the spec's
  "largest size any one step needs"). A pure rename needs no work-volume
  space, so a full work SSD could stop a move-only batch even when the
  library volume is fine. The spec mandates this exact check; it is
  conservative (it can only stop earlier, with a clear `OUT_OF_SPACE`),
  and `require_free`'s 256 MiB reserve (`space.py:20`) bounds it — not a
  finding.
- **N-4** The two pre-existing tests adapted in slice 2
  (`test_batch_runner.py::test_precondition_failure_records_the_unit_and
  _continues`, `::test_exception_after_a_terminal_op_counts_the_ops_own
  _state`) now expect the *new* plan-aligned semantics (op `skipped` by
  the precheck, row untouched) instead of the old step-level failure (op
  `failed`, row flipped to `'changed'`). That is the correct reading of
  "failed with nothing touched" (`WEB_UI_PLAN.md:392-393` — flipping the
  row is touching it), the second test keeps its original intent by
  landing its tamper between precheck and step recheck, and the PR body
  documents both adaptations — recorded here as the one existing-test
  change in the range.
- **N-5** Process note: the bead is labelled `model:opus-5.5` but this
  review ran on Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same
  mismatch recorded by `mau.2`, `mau.5`, `mau.7`, `mau.9`, `6tj.9`,
  `6tj.13`, `b8p.6`, `b8p.12`, `b8p.17` and others).

## Conclusion

All seven checklist items are ticked with the evidence above (the
crash-matrix item is not applicable to the three new/changed modules
themselves — none performs a disk change — with per-module evidence, and
is satisfied for the edit path by the new 66-point matrix over
`run_batch`). The three slices deliver the mau.10 contract line by line
against plan §6.4; the one judgment call in each (first-step-only
preconditions/staleness, schema-enforced kind allow-list, once-per-unit
space check) is the only reading consistent with multi-step units and is
documented at the code site and in the PR bodies. No safety findings;
the guard suite and the hand diff search show the range cannot replace
or delete a library file. One P3 finding filed (the three precondition
copies); five non-blocking observations recorded. **APPROVE — the
retag-then-move unit support is sound, and Phase 5 may proceed to
`organize_music-mau.14` (end-of-phase review).**
