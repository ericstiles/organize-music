# Review: Batch runner part 3 — art-unit rule and crash matrix (dnl.10.3)

Paired review of `organize_music-dnl.10.3` (part 3 of 4 of the batch runner,
catalogue id P4-4). Review target is ONLY the diff of PR #173
(`gh pr diff 173`; branch `bd/organize_music-dnl.10.3`, rebase-merged as
`a24927a`, 2026-12-28): four files — two `src` files, new
`src/organize_music/ops/batch_art.py` (92 lines) and a change to
`src/organize_music/ops/batch_runner.py` (199 → 210 lines), and two new test
files, `tests/ops/test_batch_runner_art.py` (321 lines) and
`tests/ops/test_batch_runner_crash.py` (179 lines in the merge state). Both
`src` files read line by line at the merge-commit state. (`71d` / PR #174
later extended `test_batch_runner_crash.py` to 202 lines with a purged
shape; that is out of scope here — the crash file is reviewed as merged in
`a24927a`.)

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch `dnl.4`,
`dnl.6`, `dnl.8`, `dnl.11.1` and `dnl.11.2` recorded).

## Verdict

**APPROVE WITH FINDINGS.** The diff matches the dnl.10.3 spec sentence for
sentence: the art gate is exactly the planned "an art unit runs only if every
audio unit from its source folder committed; otherwise it is skipped and
counted in skipped"; purged art is left to `run_move`'s existing purge-root
routing (dnl.10.1) with no change there; and the art-unit check is factored
into the new `ops/batch_art.py` so `batch_runner.py` stays within the
file-size limit. The tests were written first (the PR body pastes the RED run:
3 failed, 4 passed). One finding:

- **F-1 (P3, non-blocking — filed as a new bead)** — the `batch_runner.py`
  module docstring still reads "Every unit is treated as an audio unit here;
  the art-unit rule arrives in organize_music-dnl.10.3." This PR *is*
  `dnl.10.3` and it implements that rule, so the sentence is stale.

## What the diff does

- `batch_art.py` (new, 92 lines): `ArtGate` frozen dataclass (`:24-35`) —
  `art` (the set of art `unit_seq`s), `folder` (every `unit_seq` → its source
  folder's exFAT collision key), `audio` (each folder key → the audio
  `unit_seq`s that live there); `may_run(unit_seq, committed_audio)` (`:37-46`)
  returns `True` for non-art and, for art, only if every audio unit in its
  source folder is in `committed_audio` (vacuous — runs — when the folder
  holds no audio in the batch). `_folder` (`:49-54`) takes a relative path's
  source folder via `rfind("/")` and keys it with `path_key`; `_file_kinds`
  (`:57-63`) maps each `file_id` to its `files.kind` in one `IN (?)` query;
  `classify_units` (`:66-92`) builds the `ArtGate` from `run_batch`'s
  `_planned_units` grouping, taking each unit's kind from the file its first
  op references. No filesystem calls anywhere in the module — only sqlite
  reads.
- `batch_runner.py` (199 → 210): imports `classify_units` (`:26`); in
  `run_batch` it builds the gate and a `committed_units` set before the unit
  loop (`:85-86`); the cancel and stop branches change their counter from an
  absolute assignment to an accumulation (`skipped += total - index + 1`
  `:91`, `skipped += total - index` `:129`) so a gate-skip already counted in
  the loop is not clobbered; the new gate branch (`:95-101`) runs
  `_skip_ops` on the gated art's ops, does `skipped += 1`, reports progress
  and `continue`s; a fully committed unit is added to `committed_units`
  (`:121`).
- `test_batch_runner_art.py` (new, 321 lines): `ArtEnv` builds a library with
  one file per unit, a confirmed batch with one planned `move` op per unit
  (`unit_seq` 0..n-1) and a queued `batch` job; seven tests covering run /
  skip / any-of-failed / other-folder / library-root / purged-art-run /
  purged-art-skip.
- `test_batch_runner_crash.py` (new, 179 lines at merge): `CrashEnv` (same
  shape) plus a `run` helper; a parameterised crash matrix over two batch
  shapes (three audio; two audio + one library-destination art) that cuts
  power at every fs call (before/after) and, after `recover_all` on a fresh
  engine, asserts `assert_consistent` and an idempotent second recovery pass.

## Mapping (spec item → code → status)

Sources compared: dnl.10.3 "What to do" (the plan sections quoted in the
bead), PLAN §6.8 (`WEB_UI_PLAN.md:466` "Album art follows its audio"),
PLAN §6.4 (`WEB_UI_PLAN.md:393-399`), `errors.py`, `oplog_repo.py`,
`paths.py`.

| Contract item | Code | Status |
|---|---|---|
| "an art unit runs only if every audio unit from its source folder committed" | `may_run` `batch_art.py:37-46`: `all(s in committed_audio for s in self.audio.get(self.folder[unit_seq], frozenset()))` over the unit's source folder; `committed_units` populated only for fully committed units `batch_runner.py:121` | match |
| "otherwise it is skipped and counted in skipped" | `batch_runner.py:95-101`: `_skip_ops(opctx, ops)` (one durable `planned → skipped` per op, `:158-161`), `skipped += 1`, `job.report`, `continue` | match |
| "Art units whose destination is purge use the purge destination root from organize_music-dnl.10.1" | no change to `run_move` or its `dst_root` routing; the gate is destination-agnostic (`may_run` does not look at `params`); covered by `test_purged_art_runs…` (`:289`) and `test_purged_art_skipped…` (`:306`) | match |
| "Keep batch_runner.py within the file-size limit …; if it would pass the limit, move the art-unit check into a small helper module ops/batch_art.py" | `batch_runner.py` 199 → 210 (within the +10% / +15-line growth rule, `scripts/check_repo_rules.py` exit 0); the check lives in new `batch_art.py` (92 ≤ `new_max` 200) | match |
| "No handler or job registration (organize_music-dnl.10.4)" | no `web/`, `jobs/`, or handler registration touched; the only import added is `classify_units` | match |
| "Do not change the stop and cancel rules from organize_music-dnl.10.2" | `_stop_decision` / `_run_step` / streak logic unchanged; the cancel/stop *branches* only change `skipped` from `=` to `+=` (counter fix, same state writes) — stop/cancel semantics unchanged, tests byte-identical since dnl.11.2 | match |
| "Retag units arrive in P5-6" | no retag handling; `classify_units` keys units by the file's `kind` (`audio`/`art`) only | match |
| Files: `batch_runner.py`, `test_batch_runner_art.py`, `test_batch_runner_crash.py` (+ `batch_art.py` only if needed for size) | exactly those four files are in the diff | match |

## Checklist (every item answered, with evidence)

1. **Compare the code with the plan sections quoted in dnl.10.3, line by
   line.** [x] All seven spec/out-of-scope sentences mapped in the table
   above; every one matches. Beyond the quoted spec, `classify_units`
   defaults a missing file row to `_AUDIO` (`batch_art.py:84`) and takes the
   unit's kind from `ops[0]` (`:73`) — see "Considered and not filed". No
   rewrite needed.
2. **Every state transition this part adds has a crash-matrix test
   (FaultyFs before and after each fs call), followed by recovery and
   assert_consistent; "not applicable" if no disk changes.** [x] This part
   adds one *disk-reachable* behaviour — the art unit's move — which is the
   existing `run_move` op (its op-level crash matrix predates this PR, per
   dnl.11.1), and the PR's batch-level matrix
   (`test_crash_matrix_across_the_batch`, `:150-179`) sweeps `FaultyFs`
   before *and* after every fs call of `run_batch` (`count_calls` `:156-157`),
   drives the survivors through `recover_all` (`:170`), asserts
   `assert_consistent` (`:171-173`) and an idempotent second pass
   (`:176-179`), across a three-audio shape and a two-audio + one-art shape.
   The *only* other transition this part adds — the gate's
   `planned → skipped` — is a sqlite write (atomic under commit,
   state-table-validated, `oplog_repo.transition` raises `IllegalTransition`
   and writes nothing) and makes no fs call, so no torn-disk state comes from
   it (same treatment dnl.11.2 gave the batch state machine). Not
   "not applicable" wholesale — the part does make disk changes via
   `run_move` — but the fs-crash surface is fully swept.
3. **No path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run; **13 passed**
   together with the two new test files). Hand search of the diff's added
   lines for `rename|replace|unlink|remove|rmtree|move|delete`: every hit is
   docstring/comment prose, the `plan_move_params` import, `kind="move"` /
   `create_batch("rename", …)` strings, or the test fixtures writing to
   pytest `tmp_path` trees. `batch_art.py` makes zero fs calls;
   `batch_runner.py` adds only the `classify_units` sqlite read and gating
   logic — no new filesystem-mutation call in `src/`. The move op's safety
   nets (no-replace rename, collision checks, preconditions) are unchanged
   since dnl.11.1.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before the
   first disk change.** [x] File preconditions are delegated to
   `run_move._planned` (`move.py`: source stat re-check plus the row's
   `status`/`row_version` before the op may enter `intent` — verified in
   dnl.11.1 item 4, unchanged by this diff). This part's own first disk
   change is a DB write — the gate is built from a read-only
   `classify_units` before the loop (`batch_runner.py:85`), and the batch
   `→ 'running'` write (`:76-77`) is guarded by the settled-state read
   (`:70-75`); every op transition passes the state table.
5. **Errors are explicit with the documented codes; no bare except, no
   `except: pass`.** [x] The diff adds no `except` clauses to `src/`
   (`batch_art.py` has none; `batch_runner.py`'s three are the pre-existing
   `_run_step` mappings, unchanged). The crash test's `except SimulatedCrash:
   pass` (`:165-166`) is the deliberate harness catch — `SimulatedCrash`
   subclasses `BaseException` so no engine `except Exception` can swallow it
   (`faulty_fs.py:5-7`) — and is immediately followed by recovery +
   `assert_consistent`, so it is not a silent swallow; the adjacent
   `except Exception: raise` (`:167-168`, flagged `noqa: BLE001`) is an
   explicit re-raise distinguishing a real bug from a simulated crash. No
   bare `except:`, no swallowed error.
6. **Tests were written first and cover the failure cases listed in
   dnl.10.3.** [x] The PR body pastes the RED run against the pre-change
   runner (`3 failed, 4 passed` — the three "skipped when its folder audio
   failed" tests failed because the art ran instead of being skipped). All
   three spec-listed TDD cases are present: art skipped when its folder's
   audio failed (`test_art_unit_skipped_when_its_folder_audio_failed`
   `:188`), art runs when all folder audio committed
   (`test_art_unit_runs_when_its_folder_audio_all_committed` `:164`), and the
   3-unit-batch crash matrix followed by `recover_all` + `assert_consistent`
   (`test_crash_matrix_across_the_batch` `:150`). Beyond the spec: any-of
   failed (`:216`), other-folder art still runs (`:243`), library-root art
   runs vacuously (`:268`), purged art run/skip (`:289`, `:306`). This run:
   **13 passed** (no_unsafe_calls + both new test files).
7. **New files are 200 lines or fewer, signatures typed, no dead code.** [x]
   `batch_art.py` is 92 lines (≤ `new_max` 200); `batch_runner.py` 199 → 210
   (within the +10% / +15-line growth rule; `scripts/check_repo_rules.py`
   exit 0). The 321- and 179-line test files are outside the `src/**/*.py`
   file-limit glob (same house treatment as the 695-line file in dnl.11.2 and
   the 304-line one in dnl.11.1). Every new signature is typed
   (`batch_art.py:39-41,43,55,63,72`; `ArtEnv`/`CrashEnv` methods and every
   test function annotated). No dead code: `_ART`/`_AUDIO` and all three
   `ArtGate` fields are read by `may_run`. The one stale line is the module
   docstring — finding F-1.

## Quality gate

This run (repo at `origin/main` `91b3722`, this review adds only its doc):
`ruff check .` → All checks passed; `ruff format --check .` → 254 files
already formatted; `pytest -q` → **1197 passed, 2 skipped, 5 warnings**
(24.7s); `tests/test_no_unsafe_calls.py` + both new test files → **13
passed**; `scripts/check_repo_rules.py` → exit 0. (PR #173 reported 1183
passed at merge; the difference is the later merges since, incl. 71d.)

## Findings

**F-1 (P3, non-blocking — filed as a new bead, linked discovered-from
`organize_music-dnl.10.3`).** `batch_runner.py`'s module docstring
(`:13-14`) still reads: "Every unit is treated as an audio unit here; the
art-unit rule arrives in organize_music-dnl.10.3." This PR *is* `dnl.10.3`
and it implements exactly that rule — `run_batch` now calls
`classify_units` (`:85`) and gates on `may_run` (`:95`) — so the sentence is
factually stale and would mislead a reader of the module into thinking the
art gate is not implemented here. dnl.11.2 (reviewing part 2) mapped this
same line as "match" *at that time*, when the art gate genuinely "arrived
later" in `a24927a`; the implementation landing should have retired the
sentence. Cosmetic / docs only — the code clearly implements the gate — and
non-blocking for the already-merged PR. The fix is a one-line docstring edit.

## Considered and not filed

- **The misnamed parametrize id `two-audio-one-purged-art`**
  (`test_batch_runner_crash.py:149` at merge): the second shape
  (`:135-147`) is a *library-destination* art unit (`dst_root` `"library"`),
  and the adjacent comment (`:130-134`) says so verbatim — "a
  library-destination art unit" and "A purged original is deliberately left
  out". The id claims purge coverage the shape intentionally does not have.
  Purely cosmetic (it only appears in pytest `-v` ids; no assertion is
  affected) and carried forward by 71d (PR #174), which added the real purge
  shape as `one-purged-original` while leaving the legacy id. Renaming the id
  is a trivial one-liner if the owner wants it; not filed on its own.
- **`classify_units` defaults a missing file row to `_AUDIO`**
  (`batch_art.py:84`, `kinds.get(file_id, _AUDIO) == _ART`): if a planned
  op's `files` row were absent, the unit would be treated as audio (not
  art-gated) and run; `run_move._planned` then fails the op at its
  precondition (no disk change), so there is no data-safety risk, and the
  default matches the pre-gate behaviour. The planner guarantees the row
  exists for a confirmed batch's ops.
- **The unit's kind is read from `ops[0]`** (`batch_art.py:73`): the current
  planner creates single-op units (one file per unit), so `ops[0]` is the
  unit's only file. Multi-file units arrive with retag (P5-6); until then the
  first op is the unit.
- **The gate-skip path is never exercised inside the crash matrix** — the
  matrix shapes contain no failing unit (crashes only, no collisions), so
  the in-process `planned → skipped` gate branch is not taken during the
  sweep. It is a sqlite-only transition (no fs call), so there is no
  fs-crash state for it to leave; the matrix correctly covers the only
  fs-call this part adds (the art unit's move).
- **The batch row stays `running` after a mid-batch crash:**
  `assert_consistent` checks `files` rows and in-flight `operations`, not
  `batches.state`; a `running` batch is re-runnable (not in `_SETTLED`) with
  its non-crashed units still `planned` (`planned` is not an ACTIVE state,
  `invariants.py:34`). This is the pre-existing re-runnable-batch semantics
  recorded in dnl.11.2, not a property of this diff.
- **`except Exception: raise` in the crash test** (`:167-168`): a bare-ish
  `except Exception`, but it re-raises (explicitly, `noqa: BLE001`) to flag a
  real bug, and the only `pass` is the intended `SimulatedCrash` harness
  catch. Not a "bare except" or "except: pass" in the rule's sense.
