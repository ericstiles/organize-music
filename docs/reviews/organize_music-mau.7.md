# Review: retag recovery (mau.6, ops/recover_retag.py)

Paired review (catalogue P5-4-R) of `organize_music-mau.6` —
`src/organize_music/ops/recover_retag.py`: crash recovery for the retag
operation, applying the plan's §6.3 recovery table row by row, with the
dispatcher change in `src/organize_music/ops/recover.py` (registering
`retag` in `_RECOVERIES`). Review target: `origin/main` at review time
(`f45c18c`), i.e. the code as merged in PR #210 (branch
`bd/organize_music-mau.6`, single commit `cb8d83b`, parent `1e9b16d`). The
three reviewed files are unchanged on current main (`git diff cb8d83b
f45c18c` over them is empty). The PR adds 811 lines / removes 35 across six
files: `ops/recover_retag.py` +156 (new), `ops/recover.py` 84 → 97
(+26/−23), `tests/ops/test_recover_retag.py` +548 (new),
`tests/ops/test_recover.py` +21/−11, `tests/ops/test_recover_crash.py`
+16/−7, `tests/test_cli_serve.py` +31/−7 — all read line by line.

## Verdict

**APPROVE.** The recovery matches the plan's §6.3 recovery table
(`WEB_UI_PLAN.md:368-377`) and the mau.6 spec row by row, including the
guard rails the spec adds (kind rejection, planned re-run, terminal
no-op); the disk-changing rows (1, 3, 4) are restricted exactly as the
table requires, and every unlisted picture stops for a human with the disk
untouched; no code path can replace or delete a library file (the guard
test passes and the diff's only mutation calls are the two no-replace
renames plus the name-guarded temp discard); preconditions are checked
before any disk change; errors use the codes the plan names (with one
documented nuance, observation N-1); the spec's own test list is fully
implemented (each table row, the extended P5-3 crash matrix, idempotence,
registration). Quality gate green.

One finding, filed as a new issue (F-1, P3, non-blocking): the committed
crash matrix crashes `run_retag`, never the recovery pass itself — the
same gap the move review (`b8p.25`, finding F-1) found and that
`organize_music-6yg` fixed for `recover_move`. This review probed all 58
torn points (every fs call of each disk-changing row, before and after);
all settle safely with `assert_consistent` holding, so it is a coverage
gap, not a safety bug. No safety findings: nothing here blocks the rest of
Phase 5 (mau.10, mau.14).

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch `dnl.4`,
`dnl.6`, `8su.6`, `dnl.8`, `mau.2` and `mau.5` recorded).

## What the module does (and how it maps to the plan and the spec)

Sources compared line by line:

- Plan §6.3: `docs/WEB_UI_PLAN.md:349-381` (params `:350-358`; the
  planned→…→committed state table `:360-366`; the recovery table
  `:368-377`).
- Plan §6.4 startup: `WEB_UI_PLAN.md:413-421` (recover runs over every
  `intent`/`staged`/`parked`/`applied` op before the worker accepts jobs).
- Plan §8: `WEB_UI_PLAN.md:533-553` (the `NEEDS_ATTENTION` row `:546`).
- Plan §10 invariants: `WEB_UI_PLAN.md:506-517` (I7 `:515`, I9 `:517`);
  the doubled-entry caution at `:346` (quoting the §6.2 row).
- Plan §11 test strategy: `WEB_UI_PLAN.md:650-668` (the mandatory crash
  matrix `:655-661`).
- mau.6 spec (the bead): the spec block in `bd show
  organize_music-mau.6` (the six-row table, the dispatcher registration,
  "No changes to move recovery", and the "tests to write first" list).
- Supporting modules (unchanged by the PR, read for API verification):
  `ops/retag.py` (`_locs` `:72-78`, `_precondition_holds` `:104-114`,
  `_applied` `:162-179`, `run_retag` `:53-58`), `ops/recover_move.py`
  (the house pattern this module mirrors: private op-helper imports
  `:25`, kind check `:39-40`, planned re-run `:41-42`, terminal no-op
  `:43-44`), `ops/oplog_repo.py` (`transition` `:127-164`, `extra`
  rollback `:155-162`), `ops/states.py` (the retag ALLOWED table
  `:21-29`), `fsops/primitives.py` (`rename_noreplace` `:61-103`,
  `discard_temp` `:161-175`), `db/files_write_retag.py` (CAS `:63-69`),
  `errors.py` (`ErrorCode` `:28-43`).

Mapping (plan/spec item → code → status):

| Contract item | Code | Status |
|---|---|---|
| `def recover_retag(op: Operation, ctx: OpContext) -> Operation` (mau.6 spec) | `recover_retag.py:26` | match — verbatim signature |
| planned → re-run through `run_retag` (fully retryable; the spec's "planned retags never touched the disk") | `recover_retag.py:37-38` | match — `run_retag` rechecks the precondition first (`retag.py:89-90`) |
| terminal ops returned unchanged (second recovery call a no-op) | `recover_retag.py:39-40` | match — mirrors `recover_move.py:43-44` |
| kind check (spec-adjacent guard, mirrors `recover_move`) | `recover_retag.py:35-36` raises `ValueError` | match |
| P, T, K = entry at path, tmp, parked, probed with `entry_exists` on the exact names (plan `:368`) | `recover_retag.py:50-53` — the three `ctx.fs.entry_exists` probes over `_locs` (`retag.py:72-78`) | match |
| Row 1: intent/staged, P matches precondition, K absent → `discard_temp(tmp)` if T; op `failed (INTERRUPTED)`, retryable (plan `:372`) | `:61-64` → `_row1_discard_and_fail` `:114-124` (discard `:118-119` only when T; transition to `failed` with `INTERRUPTED` `:120-124`) | match |
| The doubled-entry guard before row 1: P present **and** K present (staged) → `needs_attention`, never remove either (the §6.2 caution `:346`; unlisted by the §6.3 table, so "any other combination") | `:56-60` (`"two entries exist (path and parked); run fsck on the volume"`) | match — plan-conformant; see observation N-2 for why the picture is unreachable by the op's own execution |
| Row 2: intent/staged, P mismatch → `needs_attention` (plan `:373`) | `:65-68` (via `_precondition_holds` `:62`; detail `:67`) | match |
| Row 3 (staged half): staged, P absent, K present, T present and matching → finish the swap, then the applied path (plan `:374`) | `:71-73` → `_row3_finish_swap` `:127-135`: records the park that happened on disk but whose transition did not commit (`:129-131`, `staged→parked` is legal, `states.py:26`), `rename_noreplace(tmp, path)` `:132`, fsync `:133`, transition to `applied` `:134`, then the op's own `_applied` (verify + commit, `retag.py:162-179`) | match — the intermediate `parked` record keeps the state machine honest: a crash after the rename re-enters at row 5 |
| Row 3 (parked half): parked, P absent, K present, T present and matching | `:87-90` | match |
| Row 4: parked, P absent, K present, T absent → roll back `rename_noreplace(parked, path)`, op `failed` (plan `:375`) | `:91-93` → `_row4_roll_back` `:138-144` (rename `:140`, fsync `:141`, `failed` `INTERRUPTED` `:142-144`) | match |
| Row 5: parked/applied, P present (matches tmp), K present → commit (plan `:376`) | `:77-80` → `_row5_commit` `:147-151` (parked→applied when needed `:149-150`), then `_applied` | match |
| "any other combination" → `needs_attention`, disk untouched (plan `:377`) | every fall-through: `:74`, `:82-85`, `:94` → `_needs_attention` `:154-156` | match — eleven unlisted pictures pinned in `test_recover_retag.py:313-344` |
| "T present but size/mtime mismatch" never fires a swap row | `_size_mtime_match` `:97-111` — `None` params never match (`:105-106`), stat mismatch → False (`:111`) | match — the recorded tmp size/mtime are written in `retag.py:138-140` |
| Register `retag` in `ops/recover.py`'s dispatcher (mau.6 spec) | `recover.py:41-44` (`_RECOVERIES = {"move": recover_move, "retag": recover_retag}`), dispatch `:77-82`, docstring updated `:6-7` | match — both schema-admitted kinds registered; `_no_recovery` kept as the future-kind guard (`:85-97`) |
| "No changes to move recovery" (mau.6 spec) | `recover_move.py` is absent from the diff; the move-related changes are the four pinned tests whose *pinned behaviour* changed (retag is registered now) | match — see checklist item 6 for the test changes |
| Crash matrix per §11 (`:655-661`): crash at every point, recover on a fresh context, `assert_consistent`, terminal state, second pass a no-op | `test_recover_retag.py:502-548` — the P5-3 matrix (12 FsOps calls → 24 points, re-counted this run) with `recover_all` on a fresh `RealFs` context, `assert_consistent(extra_dirs=[purge_dir, work_dir/"tmp"])` `:536-541`, and the no-op pair `:543-548` | match — see checklist item 2 for the scoped gap |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in organize_music-mau.6 and compare the
   code line by line.** [x] The mau.6 design block quotes the plan §6.3
   recovery table; `WEB_UI_PLAN.md:368-377` (plus the state table
   `:360-366` and the params `:349-358`) mapped against
   `recover_retag.py` row by row in the table above. All six table rows,
   the planned/terminal handling, the kind check and the dispatcher
   registration match; the module adds two spec-conformant guards (the
   doubled-entry check `:56-60`, the `None`-params refusal in
   `_size_mtime_match` `:105-106`). No deviation from the spec.
2. **Every state transition has a crash-matrix test (FaultyFs before and
   after each fs call) followed by recovery and assert_consistent, where
   the module performs disk changes.** [x, scoped] The spec's own
   "tests to write first" list is fully implemented:
   `test_retag_crash_matrix_settles_under_recover_all`
   (`test_recover_retag.py:502-548`) sweeps **before and after each of the
   12 FsOps calls** of the `run_retag` happy path (24 points; re-counted
   this run with the same `count_calls` probe the test uses) and at every
   point runs `recover_all` on a fresh context, asserts the op ends in
   `{planned, committed, failed, needs_attention}` (the spec's three
   terminal states plus `planned` — a crash before the intent transition
   leaves the op where `recover_all` intentionally leaves it, pinned in
   `tests/ops/test_recover.py::test_planned_ops_are_untouched_and_report_is_zero`),
   `assert_consistent` over root + purge + work/tmp (`:536-541`), and a
   zero report + identical DB and disk snapshots on the second pass
   (`:543-548`). Scope note: the matrix crashes the **op**, never the
   recovery pass itself — `recover_retag`'s own disk-changing rows
   (`discard_temp` `:118-119`, the two `rename_noreplace` `:132`, `:140`)
   run under a clean `RealFs` in every committed test. That is the
   pre-existing house gap for recovery modules (`recover_move` has the
   committed in-isolation sweep `tests/ops/test_recover_torn.py` from
   `organize_music-6yg`, filed after `b8p.25`'s F-1). This review probed
   all 58 torn points of `recover_retag` (every fs call of each
   disk-changing row, before and after; probes at `/tmp/torn_retag_probe.py`):
   **all settle safely** — rows 1/3/4/5 to their terminal outcomes with
   `assert_consistent` holding and a third call a no-op — so the gap is
   coverage, not a safety bug: **finding F-1, filed as a new P3 issue**
   (see below). The move precedent (`b8p.25` F-1 → `6yg`, P3,
   non-blocking) sets both the classification and the shape of the fix.
3. **No code path can replace or delete a library file:
   `tests/test_no_unsafe_calls.py` passes and you searched the diff
   yourself for rename/replace/unlink/remove/rmtree/move.** [x]
   `pytest tests/test_no_unsafe_calls.py` → **3 passed** (this run; it
   greps all of `src/organize_music` outside `fsops/`). Hand search of the
   diff's added `src/` lines (`git diff 1e9b16d cb8d83b -- src/ |
   grep -E 'rename|replace|unlink|remove|rmtree|shutil.move|os.remove'`)
   → the only call-site hits are the two
   `ctx.fs.rename_noreplace` (`recover_retag.py:132`, `:140`) — the
   sanctioned no-replace primitive (`primitives.py:61-103`: `lexists`
   pre-check, `RENAME_NOREPLACE`/`RENAME_EXCL`, raises
   `DestinationExists`, **no fallback to a replacing rename**) — plus the
   guarded `ctx.fs.discard_temp` (`:119`, which unlinks only a
   `work_dir/tmp/op-<digits>` name, `primitives.py:161-175`). The two
   further hits are comments (`:57`, `:130`). The added *test* lines do use
   bare `Path.rename`/`unlink` — fixture code building the crash pictures,
   not library mutation. Invariant I7 (`§10:515`) holds.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before
   the first disk change.** [x] The only disk change the module makes
   before a check is impossible to reach: row 1 runs
   `_precondition_holds` (`retag.py:104-114`: `os.stat` of the exact
   path, `size`, `mtime_ns`, row `status='present'` + `row_version`) at
   `recover_retag.py:62` **before** the `discard_temp` at `:118-119`, and
   row 1 only fires when K is absent (the original is parked nowhere);
   rows 3/4/5 gate their renames on `_size_mtime_match`
   (`:103-111`, `:78`, `:88`) before `:132`/`:140`; every other picture
   changes nothing. The planned re-run (`:38`) re-enters `run_retag`,
   whose `_planned` rechecks the full precondition before its first
   disk change (`retag.py:89-90`, `:120`).
5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The module emits exactly two
   codes: `INTERRUPTED` (rows 1 and 4, `:123`, `:143` — the code the
   plan's own recovery table names, `WEB_UI_PLAN.md:372`, `:375`) and
   `NEEDS_ATTENTION` (all fall-throughs via `_needs_attention` `:156`;
   a member of the §8 taxonomy, `errors.py:40`, `WEB_UI_PLAN.md:546`).
   Both carry explicit detail strings naming the picture (`:59`, `:67`,
   `:74`, `:83`, `:85`, `:94`, `:96`, `:123`, `:143`). The module's only
   `except` is `except FileNotFoundError` in `_size_mtime_match`
   (`:109`, converting a vanished file to `False`, not swallowing).
   `grep -nE 'except\s*:'` over the PR's six files → 0; `except: pass` →
   0. The two test-side `except` clauses are the crash-matrix's
   `except SimulatedCrash: pass` (the expected injection) and
   `except Exception: raise  # noqa: BLE001` (`test_recover_retag.py:518-519`).
   The repo's `tests/test_no_silent_except.py` → 4 passed (this run).
   One nuance in N-1: `INTERRUPTED` is an op-level marker, not a member of
   the `ErrorCode` enum — exactly as in the reviewed `recover_move.py:84`.
6. **Tests were written first and cover the failure cases listed in
   organize_music-mau.6 (collision, precondition failed, crash at each
   step).** [x] The spec's "tests to write first" list, item by item:
   "one test per table row built directly" → the row builders
   (`test_recover_retag.py:103-191`) plus the row tests: row 1 with and
   without the temp (`:212-221`), row 2 mismatch (`:229-240`), row 3 from
   staged and parked (`:248-264`), row 4 roll back (`:272-282`), row 5
   from parked and applied (`:290-305`), eleven unlisted pictures →
   `needs_attention` with the disk untouched (`:313-344`); the "collision"
   class (two entries at once) is pinned as the staged `path_and_parked`
   picture (`:320`) and the `:56-60` guard; "precondition failed" →
   row 2 (`:229-240`) plus the planned re-run whose source changed
   (`:361-372`, failing `PRECONDITION_FAILED` with the row flipped to
   `changed`); "crash at each step" → the 24-point extended matrix
   (`:502-548`). Beyond the spec's list the PR adds: terminal no-op
   (`:375-383`), kind rejection (`:386-402`), dispatcher registration
   (`:410-427`), and per-row idempotence over nine builders (`:435-457`).
   Focused: `pytest tests/ops/test_recover_retag.py` → **40 passed**
   (this run). Process note: the PR is a single commit, so the red→green
   sequence is not auditable from history (same recorded caveat as
   `mau.2` and `mau.5`); the coverage requirement is fully met.
   The four pre-existing tests that pinned the *old* behaviour ("an
   active retag op has no registered recovery and goes to
   `needs_attention`") change with the behaviour, same intent, and are
   documented in the commit message: `test_recover.py::test_unknown_kind_goes_to_needs_attention`
   and `::test_unexpected_terminal_outcome_fails_loudly` now patch the
   `_RECOVERIES` registry; `test_recover_crash.py::test_needs_attention_transition_commit_crash`
   empties it; `test_cli_serve.py::test_recover_needs_attention_exits_1`
   uses a properly shaped retag op whose file changed on disk (the §6.3
   mismatch row). None is weakened or deleted.
7. **Files are <= 200 lines, typed signatures, no dead code.** [x] File
   limit probe (this run, mirroring the AGENTS_LOCAL settings
   new_max=200 / cap=300 / 10% / 15; `/tmp/filelimit_probe.py` over the
   PR diff, base `1e9b16d`): `ops/recover_retag.py` 0 → **156** OK (new,
   under `new_max`); `ops/recover.py` **84 → 97**, allowed
   `84 + max(8, 15) = 99` OK; `ops/retag.py` (200) is unchanged and
   outside the diff. Every signature in both modules is annotated (the
   five row helpers `recover_retag.py:114-156`, `_size_mtime_match`
   `:97`, `_recover_active` `:44`, `recover.py:47`, `:77`, `:85`). No
   dead code: all six imports of `recover_retag.py` are used
   (`_applied` `:135`, `:151`; `_locs` `:50`; `_precondition_holds`
   `:62`; `run_retag` `:38`; `TERMINAL` `:39`); the private
   cross-module import mirrors the reviewed house pattern
   (`recover_move.py:25` imports `move._dest_base`, `run_move`).
   `scripts/check_repo_rules.py`'s cap check runs inside the gate
   (`tests/test_check_repo_rules.py` → 9 passed, this run).

## Probes (this run)

- **File-limit probe** (`/tmp/filelimit_probe.py`, run with
  `.venv/bin/python`): `recover_retag.py` 0→156 OK (new), `recover.py`
  84→97 (allowed 99) OK. Exit 0.
- **Torn-recovery probe** (`/tmp/torn_retag_probe.py`): for each
  disk-changing row picture the clean `recover_retag` pass makes
  row1-intent **4**, row1-staged **4**, row3-staged **5**, row3-parked
  **5**, row4 **5**, row5-parked **3**, row5-applied **3** FsOps calls →
  **58 crash points** (before + after each). At every point the second
  clean `recover_retag` settled the op to a terminal state (rows 1/3/5 →
  their committed/failed outcomes; the three row4 points where the
  rollback rename persisted without the `failed` transition commit →
  `needs_attention`, observation N-2), `assert_consistent` held over
  root + purge + work/tmp with the original's hash seen exactly once, and
  a third call was a no-op. **Result: ALL SAFE** — coverage gap, not a
  safety bug (precedent: `b8p.25` F-1 → `6yg`).
- **Crash-point probe** (`/tmp/crashpoints_probe.py`, mirroring the test's
  measurement; the sandbox `/tmp` holds 337 MiB free, above the 256 MiB
  reserve, so the space check was stubbed only to measure the call count):
  the `run_retag` happy path makes **12** FsOps calls → **24** crash
  points, all swept by `test_retag_crash_matrix_settles_under_recover_all`.
- **Quality gate** (branch `bd/organize_music-mau.7` at `origin/main`
  `f45c18c`): `.venv/bin/ruff check .` → "All checks passed!";
  `.venv/bin/ruff format --check .` → "298 files already formatted";
  `.venv/bin/pytest -q` → **1440 passed, 2 skipped, 5 warnings in
  44.14 s**. Focused: `pytest tests/ops/test_recover_retag.py
  tests/ops/test_recover.py tests/ops/test_recover_crash.py
  tests/test_no_unsafe_calls.py tests/test_no_silent_except.py
  tests/test_cli_serve.py -q` → 67 passed.
- **Unsafe-call diff search**: `git diff 1e9b16d cb8d83b -- src/ |
  grep -nE 'rename|replace|unlink|remove|rmtree|shutil.move|os.remove'`
  → two call sites (`recover_retag.py:132`, `:140`, both
  `ctx.fs.rename_noreplace`) plus the guarded `discard_temp` at `:119`
  (name-guarded to `op-<digits>` temp names); the remaining hits are
  comments or test-fixture code.
- **Stale-commit corner** (shared with the reviewed move): if the `files`
  row's `row_version` advances between planning and recovery, the
  committed transition's `extra` raises `StaleRow`
  (`files_write_retag.py:68-69`), `oplog_repo.transition` rolls back
  (`:155-162`) and re-raises, leaving the op non-terminal and the pass
  loud — the exact behaviour of the reviewed `recover_move._dst_only`
  (`recover_move.py:114-119`) and `move._applied` (`move.py:176-179`);
  the disk stays consistent (original parked, swap at the path). Recorded
  as observation N-3, not a finding.

## Findings

- **F-1 (minor, coverage — filed, non-blocking):** the committed crash
  matrix never crashes the retag recovery pass itself.
  `test_retag_crash_matrix_settles_under_recover_all`
  (`test_recover_retag.py:502-548`) injects every crash into `run_retag`
  and then recovers on a clean `RealFs`; a torn *recovery* — a crash
  inside `recover_retag`'s own disk changes (`discard_temp`
  `:118-119`, the `rename_noreplace` `:132` and `:140`, the `fsync_dir`
  `:133` and `:141`) — is covered by no committed test. The 58-point probe
  above (all settle safely; `assert_consistent` holds; third call a
  no-op) shows this is a coverage gap, not a safety bug — the same
  finding, classification and fix shape as `b8p.25` F-1, which
  `organize_music-6yg` resolved for `recover_move` with
  `tests/ops/test_recover_torn.py`. **Filed as a new P3 issue**
  (id below) with `discovered-from: organize_music-mau.7`; like `6yg` it
  does not block the next phase.

## Observations (non-blocking; not filed)

- **N-1** `INTERRUPTED` (rows 1 and 4, `recover_retag.py:123`, `:143`) is
  not a member of the `ErrorCode` enum (`errors.py:28-43`) and does not
  appear in the §8 table (`WEB_UI_PLAN.md:533-553`); it is the op-level
  failure marker the plan's recovery tables name (`:372`, `:375`, and the
  §6.2 move table `:342`) and is stored as the op row's free-text
  `error_code` on `failed`. Identical to the reviewed
  `recover_move.py:84`, so it is a house pattern, not a regression. A
  plan-level doc note listing it in §8's table would make the taxonomy
  complete, but the §8 table is a request/batch-level vocabulary and the
  plan deliberately keeps recovery markers in the state tables.
- **N-2** A torn row-4 rollback — the `rename_noreplace(parked, path)`
  persisted but the `failed` transition's commit did not (probe points
  row4 4/after, 5/before, 5/after) — leaves the op `parked` with the
  original restored at its path and nothing parked; the next recovery
  finds "entry at path but nothing parked" and stops for a human
  (`recover_retag.py:85`). Safe (no data loss, disk consistent, row
  matches disk) and exactly what the plan's "any other combination" row
  prescribes, but a human must confirm the restored file by eye. The
  staged doubled-entry picture (`:56-60`) is the same conservative
  family: reachable only by external interference (the op's own execution
  cannot leave `staged` with both P and K present — reaching the swap
  requires the `staged→parked` commit first), so the fsck warning is the
  right call.
- **N-3** The stale-commit corner (probe above): `StaleRow` in the
  committed transition's `extra` propagates out of `recover_all`, leaving
  the op non-terminal and the startup pass loud; disk stays consistent.
  Identical to the reviewed move (`recover_move.py:114-119`,
  `move.py:176-179`); a future issue that wants the pass to survive one
  stale op would touch both recoveries, which is out of scope here.

## Conclusion

All seven checklist items are ticked with the evidence above; the quality
gate passes on the branch; the retag recovery matches the plan's §6.3
table line by line, cannot replace or delete a library file, is crash-safe
at rest under the plan's invariants, and its committed test suite covers
the spec's full list. The one finding (F-1, the missing in-isolation
torn-recovery matrix) is a P3 coverage gap filed as a new issue — the
same classification the move review gave its twin finding — and there are
no safety findings. The retag recovery is approved as implemented; Phase
5 may proceed to `organize_music-mau.10`.

## Filed issues

- `organize_music-9ix` (P3): Recovery crash matrix: crash `recover_retag`
  itself at every fs call (torn recovery). `discovered-from:
  organize_music-mau.7`; like `organize_music-6yg` (the move twin) it does
  not block the next phase.
