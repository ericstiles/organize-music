# Review: Pattern planner (dnl.5)

Paired review of `organize_music-dnl.5` (the pure pattern planner, plan C5/C6,
P4-2: `src/organize_music/ops/plan_types.py`, `src/organize_music/ops/plan_pattern.py`,
`src/organize_music/db/track_rows.py` plus `tests/ops/test_plan_pattern.py`; PR #162,
commit `2262ad8`, merged 2026-12-26). The review target is the code as it is on
`origin/main` at review time (`2262ad8`, the merge commit itself). The diff
`60bbff2..2262ad8` adds four new files (838 insertions / 0 deletions:
`track_rows.py` +80, `plan_pattern.py` +151, `plan_types.py` +57,
`test_plan_pattern.py` +550) and touches no existing file — all read line by line.
Catalogue id P4-2-R.

## Verdict

**APPROVE.** No safety findings: the module is pure (no disk access, no DB writes,
no replace/delete path; `tests/test_no_unsafe_calls.py` → 3 passed; hand search of
the diff for `rename|replace|unlink|remove|rmtree|move|delete` → every hit is prose,
a status string, the `MOVE = "move"` constant, or the `plan_move_params` import — a
pure function, `move.py:27-37`). One P3 documentation finding, **F-1** (two
docstrings in `plan_types.py` understate the produced values), filed as
`organize_music-6u5`; it is non-blocking and blocks nothing in the next phase.
dnl.5's acceptance criterion (100% branch coverage on `plan_pattern.py`) holds:
54 stmts, 12 branches, 0 partial → 100% (this run, matches PR #162's claim).

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (same mismatch `dnl.4` and `8su.6`
recorded).

## What the module does (and how it maps to the plan and the contract)

Sources compared line by line:

- Plan C5: `docs/WEB_UI_PLAN.md:113-133` (never overwrite; taken = disk + DB +
  batch target, case-insensitive after NFC; keeper rules 1-3; `-copy-N` lowest N
  free on disk, in the DB, and in the batch; N fixed at preview,
  `PRECONDITION_FAILED` at run; manual override).
- Plan C6: `docs/WEB_UI_PLAN.md:135-177` (placeholder table, default template,
  N1-N5 prefixes, caps, unknown placeholder is a validation error).
- Plan §6.2: `docs/WEB_UI_PLAN.md:324-333` (move op `params_json`
  `{src, dst, via, created_dirs, dst_root}`; state table).
- dnl.5 spec (the bead): the frozen types, the `plan_pattern` signature, the
  per-row rules (override validated or template rendered; unchanged; C5 with
  vacated keys; `renamed_copy`; one move step with `via`), `TrackRow`, out-of-scope
  "No art, No DB writes".
- The PR's five design decisions (PR #162 "Design decisions to check"): vacated
  keys, case-only claims as `already_there=True`, `via` at preview time,
  `changed` rows planned, bad template raises up front.

Mapping (plan/spec item → code → status):

| Contract item | Code | Status |
|---|---|---|
| `PlannedStep` frozen dataclass: `kind: str`, `params: Mapping[str, object]` | `plan_types.py:22-32` | match, field-for-field |
| `PlannedUnit` frozen dataclass: `file_id: int; status: str; current: str; proposed: str \| None; steps: tuple[PlannedStep, ...]; message: str = ''` | `plan_types.py:35-57` | match, field-for-field |
| statuses `ok`, `unchanged`, `renamed_copy`, `invalid`, `unsupported` | `UNIT_STATUSES` `plan_types.py:19`; produced by `_classify` `:97-113` and `_finalize` `:141` | match |
| `plan_pattern(rows: Sequence[TrackRow], template: str, overrides: Mapping[int, str], taken_keys: Set[str], multi_disc_albums: frozenset[tuple[str, str]]) -> list[PlannedUnit]` | `plan_pattern.py:55-61` | match, verbatim |
| `TrackRow` frozen, FileRow fields plus `TrackMetadata` and bitrate, new `db/track_rows.py` allowed | `track_rows.py:20-47`: all 16 `FileRow` fields (checked against `files_repo.py:47-66`), flattened, plus `track` and `bitrate_kbps` | match (flattening documented, `track_rows.py:24-27`) |
| proposed = override validated with `paths.validate_relative`; unsafe → `invalid` | `plan_pattern.py:132-134` (validation) and `:106-111` (catch → `invalid` unit) | match |
| else `naming_vocab.render_path`; a row that cannot render a safe path → `invalid`, batch continues | `plan_pattern.py:135` (render) and `:106-111` (per-row catch) | match |
| same path → `unchanged`, no steps | `plan_pattern.py:112-113` (exact string equality) | match (a case/NFC-only difference is a move, handled as case-only — C5 key semantics) |
| claims go to `copy_suffix.assign_suffixes` with `taken_keys` minus the keys this batch vacates | `plan_pattern.py:76-81` (`assign_suffixes(claims, taken_keys - vacated)`); vacating at `:114-117` (non-case-only move vacates its current key; case-only vacates nothing and is claimed `already_there`, `:77`) | match |
| suffixed → `renamed_copy` | `plan_pattern.py:140-142` (final != proposed) | match |
| each changed unit gets one `PlannedStep('move', {src, dst, via})`, `via` set when `paths.is_case_only` | `plan_pattern.py:143-144`: `plan_move_params` (`move.py:27-37`, `via` from `is_case_only`) | matches the spec letter; the params dict is the full 5-key `params_json` of plan §6.2 (`WEB_UI_PLAN.md:325-327`) — the docstring understates it, **F-1** |
| No art (P4-2b), no DB writes (route persists units as a draft batch) | pure module; imports `plan_pattern.py:32-36` are all pure (`naming_vocab`, `paths`, `track_rows`, `copy_suffix`, `plan_move_params` only) | match |
| result follows input order | `plan_pattern.py:72-85` (one slot per row, same order; `finals` lookup by `file_id`) | match |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in dnl.5 and compare the code line by
   line.** [x] Plan C5 (`WEB_UI_PLAN.md:113-133`), C6 (`:135-177`) and §6.2
   (`:324-333`) mapped against the three new files in the table above; the dnl.5
   spec's types, signature and per-row rules are matched item for item. One doc
   gap (F-1) filed as `organize_music-6u5`.
2. **Every state transition has a crash-matrix test (FaultyFs before and after
   each fs call) followed by recovery and assert_consistent, where the module
   performs disk changes.** [x] N/A: the module performs no disk changes (pure).
   Evidence: the diff adds exactly four files; the three `src/` files' imports are
   `plan_pattern.py:32-36`, `plan_types.py:12-13`, `track_rows.py:14-17` — no
   filesystem or DB module (the `move` import is `plan_move_params`, a pure
   string function, `move.py:27-37`); `tests/ops/test_plan_pattern.py` is plain
   "data in, units out" (its module docstring says so) and imports no fault
   injection. The state transition that does disk work (the move op) already has
   its crash-matrix suite (P1 phase 1, unchanged by this diff).
3. **No code path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand search of the
   full diff `60bbff2..2262ad8` for `rename|replace|unlink|remove|rmtree|move|delete`
   → every hit is prose, a status string (`renamed_copy`), the `MOVE = "move"`
   constant (`plan_types.py:16`), or the `plan_move_params` import
   (`plan_pattern.py:35`) — a pure function. Zero `os.*`/`shutil.*`/`fs.*`
   mutation calls in the diff.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before the
   first disk change.** [x] N/A at preview time: no disk change in this module;
   the check is the executor's job. Evidence: the planner documents it
   (`plan_pattern.py:38-41` and `:66-69`: the move op re-checks its precondition
   at run time, failing `PRECONDITION_FAILED` so it can be re-previewed), and the
   move op performs it before its first rename (`move.py:69-80`: `os.stat` size
   and mtime_ns, row `status` and `row_version`), plan C5
   (`WEB_UI_PLAN.md:128-130`).
5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The diff contains exactly **one**
   `except` — `plan_pattern.py:108`:
   `except (paths.InvalidPath, naming_vocab.InvalidTemplate) as exc:` — named
   types, converted into an `invalid` unit carrying `str(exc)` as its message
   (`:109-111`); the batch continues around it. `grep -cE 'except\s*:'` over the
   diff → **0** (no bare `except:`, no `except: pass`). Whole-request failures
   raise the documented `InvalidTemplate` (`plan_pattern.py:71`, the route maps
   it to 422); per-row failures become units with documented statuses and
   messages (`_unsupported_message`, `:148-151`).
6. **Tests were written first and cover the failure cases listed in dnl.5
   (collision, precondition failed, crash at each step).** [x] PR #162's body
   pastes the RED run (collection error: "modules absent", `2 warnings, 1 error
   in 0.09s`). All six required cases are present in
   `tests/ops/test_plan_pattern.py`: 2-disc default template with N4 prefixes
   (`:124`); in-batch swap, keys vacated (`:165`); collision with an existing
   unrelated file → `renamed_copy` (`:184`); override `../x` → `invalid`
   (`:202`); case-only change sets `via` (`:214`, folder-less variant `:231`);
   unchanged → no steps (`:239`, template-rendered variant `:252`). "Precondition
   failed, crash at each step" is N/A for a pure module (no fs call to crash
   around; the runtime net is the move op's, item 4). 34 tests → **34 passed**
   (this run).
7. **Files are ≤ 200 lines, typed signatures, no dead code.** [x]
   `plan_pattern.py` = **151 lines**, `plan_types.py` = **57**, `track_rows.py` =
   **80** (all new, under the 200 limit; the test file's 550 lines are outside
   the `src/**/*.py` limit). Every signature annotated: `plan_pattern.py:55`,
   `:88`, `:120`, `:138`, `:148`; `track_rows.py:49`. No dead code: `_MOOVABLE`
   (`:42`) is used at `:96`; every private helper is called; `UNIT_STATUSES` and
   `TrackRow.from_file` are public API for the P4-6 route (module docstrings) and
   are pinned by tests (`test_plan_pattern.py:116-118`, the `_row` helper).

## Probes (this run, `/tmp/probe_dnl6.py`)

Edge cases of the vacated-keys / C5 composition the test suite does not cover:

- **P1 three-way cycle** (each of three files overrides to the next file's
  current spot, all keys in `taken`): all three `ok` plain — cycles are allowed
  as well as swaps, because every mover vacates its own key.
- **P2 case-only mover vs incoming on the same key**: the case-only file keeps
  its plain target (claimed `already_there`, `via` set) and the incoming file is
  `renamed_copy` (`b/y-copy-1.mp3`, `via=None`). No spurious suffix on the
  case-only unit.
- **P3 a `changed` row vacates its (stale) key for an incoming claim**: both
  units plan `ok` plain. Safe by the runtime net: at run time the move op's
  precondition re-check (`move.py:69-80`) fails the stale row
  (`PRECONDITION_FAILED`), and if its file still stands at that path the
  destination check (`move.py:86-89`) fails the other unit (`COLLISION`);
  `rename_noreplace` never overwrites. The preview shows intent; retry
  re-previews (plan C5 `:128-130`).
- **P4 five-way collision, `taken` includes the plain target**: all five
  suffixed; **all 120 input orderings give identical finals** (`copy-1..5`
  assigned by bitrate rank), no duplicate final keys — determinism holds through
  the planner, post-rc8.
- **P5 rc8 cross-group scenario at planner level** (one group's suffix family
  reaches another group's plain target): deterministic, no duplicate final keys;
  the low-bitrate file keeps the plain `c/T-copy-1.mp3` (it is the only claim on
  that target) and the 128 kbps incoming file lands on `c/T-copy-2.mp3` —
  exactly plan C5's per-target keeper rule plus "N free ... in the batch"
  (`WEB_UI_PLAN.md:118-124`). The suffixer's behavior was approved in the dnl.4
  review (post-rc8); nothing new for dnl.5.
- **P6 duplicate `file_id` in `rows`** (degenerate): no crash; both slots resolve
  to one final (`dict` last-wins in the suffixer's result). Caller invariant
  (one row per selected file), not a module bug.
- **P7 case-only claim whose key and `-copy-1` are both in `taken`**: the claim
  is `already_there`, ranks first, keeps its plain target with `via` set. A
  *suffixed* case-only final is unreachable (`already_there` always wins its
  group), so "drop `via` after suffixing" cannot arise.

## Quality gate

This run (repo at `origin/main` `2262ad8` + this review's doc): `ruff check .`
→ All checks passed; `ruff format --check .` → 234 files already formatted;
`pytest -q` → **1099 passed, 1 skipped, 5 warnings** (identical to PR #162's
reported gate). `tests/ops/test_plan_pattern.py` → **34 passed**;
`tests/test_no_unsafe_calls.py` → **3 passed**. Per-file branch coverage
(`coverage run --branch` on the planner's tests): `plan_pattern.py`
**54 stmts, 12 branch, 0 partial → 100%**; `track_rows.py` **27 stmts → 100%**;
`plan_types.py` **17 stmts → 100%** — matches PR #162's claim and dnl.5's
acceptance criterion. No `src/` file is touched by this PR, so the file-limit
check is unaffected.

## Findings

**F-1 (P3 documentation) — filed as `organize_music-6u5`; non-blocking.** Two
docstrings in `src/organize_music/ops/plan_types.py` understate what
`plan_pattern` produces:

1. `PlannedStep` (`plan_types.py:26-28`) says "A move step's params are
   `{src, dst, via}`", but the step's params dict is the full
   `plan_move_params` result `{src, dst, via, created_dirs, dst_root}`
   (`plan_pattern.py:143-144`; `move.py:37`; plan §6.2,
   `WEB_UI_PLAN.md:325-327`).
2. `PlannedUnit.proposed` (`plan_types.py:46-48`) says "the planned destination,
   or `None` when nothing can be planned", but for an `invalid` unit caused by an
   unsafe override, `proposed` holds the raw rejected override string
   (`plan_pattern.py:109-111`; asserted at `test_plan_pattern.py:209`, `:480`,
   `:491`) — intentional echo for the preview, but not a "planned destination".

Both are doc-only: the behaviors are intentional, tested, and safe (the `invalid`
unit carries no steps, so the echoed string is display data only, gated by
status). Classification: polish (P3), not safety; nothing in the next phase
(dnl.7, dnl.16) depends on the wrong reading.

## Considered and not filed

- **Duplicate `file_id` in `rows`** (probe P6): degenerate input against the
  caller invariant; no crash, one final per id. Same reasoning dnl.4 applied to
  the suffixer's dict result.
- **Cross-group suffix interplay** (probe P5): a lower-bitrate file keeps a
  plain `-copy-N` name while a higher-bitrate incoming file is pushed to
  `-copy-(N+1)`; this is plan C5's per-target keeper rule plus "N free in the
  batch", and the sorted-group determinism is documented in
  `copy_suffix.py:66-75` and approved in the dnl.4 review (post-rc8).
- **`changed` rows vacate their stale key** (probe P3): safe by the move op's
  runtime net (item 4); the preview is intent, not a promise.
- **Suffixed case-only finals**: unreachable (`already_there` always ranks first
  in its key group, `copy_suffix.py:50-60`; probe P7) — no `via` ambiguity.
- **NFD-vs-NFC current paths**: `is_case_only`/`path_key` are NFC-normalised
  (`paths.py:28-30`), so a case-only rename of a non-NFC record is detected
  correctly; in the worst case (disk holds both normalizations) the move op
  fails safely (`rename_noreplace` → `EEXIST`) rather than overwriting. A
  pre-existing data concern, not introduced by this diff.
- **`UNIT_STATUSES` / `TrackRow.from_file` unused inside `src/` today**: public
  API for the P4-6 route (module docstrings name it), pinned by tests — not
  dead code (checklist item 7).
