# Review: Edit planner (pure) (mau.8, ops/plan_edit.py)

Paired review (catalogue P5-5-R) of `organize_music-mau.8` —
`src/organize_music/ops/plan_edit.py`: the pure planner for PLAN §9.3
screen 4 ("Edit field"), turning "set <field> to <value> on these files"
into per-file `PlannedUnit`s with an optional re-path (owner decision
Q-8). Review target: `origin/main` at review time (`ea74924`), i.e. the
code as merged in PR #211 (branch `bd/organize_music-mau.8`, single
commit `f45c18c`, parent `cb8d83b`). The two reviewed files are
unchanged on current main (`git diff f45c18c ea74924` over them is
empty). The PR adds 724 lines across two files, both new:
`ops/plan_edit.py` +195, `tests/ops/test_plan_edit.py` +529 — both read
line by line.

## Verdict

**APPROVE.** The planner matches the plan sections quoted in
`organize_music-mau.8` (C5, C6, C7, §6.3, §6.4, §6.9, §9.3 screen 4,
§9.4, §14 Q-8) and the spec row by row: unsupported extension,
unchanged, the retag step with its preview-time-fixed `parked`, the
Q-8 re-path restricted to already-organised rows, C5 collision
resolution on both the purge and the move side (with the batch's
vacated keys subtracted, the house pattern of `plan_pattern`), whole-
request `ValueError` on bad field/value/template, and per-row
failures that stay units so the batch continues. The module is pure:
no disk access, no DB writes, no mutation call of any kind (the guard
test passes and the diff's only `replace` hits are
`dataclasses.replace` on the track metadata). The crash-matrix
checklist item does not apply: the module performs no disk changes
(evidence below); the matrices for the executors that run these units
are committed and already reviewed (retag: `mau.4`/`mau.6`, reviews
`mau.5`/`mau.7`; move: `b8p.22`). Tests were written first and cover
every failure case the spec lists; the bead's own acceptance
criterion — 100% branch coverage on `plan_edit.py` — holds. Quality
gate green.

No findings. Three non-blocking observations (N-1..N-3), none filed.
Nothing here blocks the rest of Phase 5 (`mau.10`, `mau.14`).

Process note: the bead is labelled `model:opus-5.5` but this review
ran on Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch
`dnl.4`, `dnl.6`, `8su.6`, `dnl.8`, `mau.2`, `mau.5` and `mau.7`
recorded).

## What the module does (and how it maps to the plan and the spec)

Sources compared line by line:

- Plan C5: `docs/WEB_UI_PLAN.md:113-133` (never overwrite; rule-based
  `-copy-N`; taken = disk + DB + same-batch target, case-insensitive
  after NFC; keeper rules 1–3).
- Plan C6: `WEB_UI_PLAN.md:135-176` (vocabulary; unknown placeholder
  is a validation error `:176`).
- Plan C7: `WEB_UI_PLAN.md:179-190` (tags in the file; writes
  supported for mp3 and m4a only `:190`; the file is the source of
  truth for tag values).
- Plan §6.3: `WEB_UI_PLAN.md:349-381` (retag op params `:350-358`;
  `parked` "fixed at preview time" `:355`).
- Plan §6.4: `WEB_UI_PLAN.md:383-394` (preview then confirm; the job
  re-checks every `expect_row_version` `:388-390`; "retag before
  move" `:391`).
- Plan §6.9: `WEB_UI_PLAN.md:484-499` (purge folder mirrors the
  library structure; `-copy-N` so nothing is ever overwritten).
- Plan §9.3 screen 4: `WEB_UI_PLAN.md:596`; §9.4 input validation:
  `:615-616` (value ≤ 255, no control characters).
- Plan §10 invariants: `WEB_UI_PLAN.md:515` (I7: library files are
  never replaced or deleted), `:517` (I9).
- Plan §14 Q-8: `WEB_UI_PLAN.md:733` ("Editing a field re-applies the
  pattern only to already-organised files").
- mau.8 spec (the bead): the "What to do" block in `bd show
  organize_music-mau.8` (signature, `EDITABLE`, per-row rules,
  validation, "No execution, no DB writes", the seven tests to write
  first).
- Supporting modules (unchanged by the PR, read for API
  verification): `ops/copy_suffix.py` (`Claim` `:20-33`,
  `assign_suffixes` `:63-104`, `with_copy` `:36-47`), `ops/move.py`
  (`plan_move_params` `:26-37`), `ops/plan_types.py` (`PlannedStep`
  docstring `:23-39` — the preview-subset house pattern; `UNIT_STATUSES`
  `:19`), `ops/plan_pattern.py` (the house pattern: `:73-81` vacated
  and claims, `:143-144` the move-step shape), `naming_vocab.py`
  (`validate_template` `:44-55`, `render_path` `:96`,
  `InvalidTemplate` `:27`), `paths.py` (`path_key` `:28-30`,
  `is_case_only` `:100-102`), `models.py` (`FIELD_NAMES` `:90-98`,
  `MISSING` `:26`), `metadata.py` (`MIN_YEAR`/`MAX_YEAR` `:19-20`),
  `tags/writer.py` (`SUPPORTED_EXTS` `:27`, no module-level side
  effects), `db/track_rows.py` (`TrackRow` `:21-47`).

Mapping (plan/spec item → code → status):

| Contract item | Code | Status |
|---|---|---|
| `plan_edit(rows, field, value, repath_template, taken_keys, purge_taken, multi_disc_albums) -> list[PlannedUnit]` (mau.8 spec) | `plan_edit.py:160-168` | match — verbatim signature |
| `EDITABLE` = the eight spec fields | `:40` (= `models.FIELD_NAMES`, `models.py:90-98`); pinned by `test_editable_is_the_eight_fields` (`test_plan_edit.py:235-245`) | match |
| ext not in mp3/m4a (C7 `:190`) or no recorded path → `unsupported`, no steps | `:106-112` | match |
| current value equals value → `unchanged` | `:115-116` + `_values_equal` `:69-78` (int fields by leading integer: 3 equals `"3/12"`; text after stripping) | match |
| retag step `{before:{field: old}, after:{field: value}, parked}` | `:144-145` | match — the §6.3 preview subset; `tmp`, `path`, `parked_dirs`, `expect_*` are op-id/runtime keys the route recomputes (the house pattern, `plan_types.py:24-32`) |
| `parked` = the original's purge place mirroring the library path, `-copy-N` (C5) against `purge_taken`, fixed at preview time (§6.9; §6.3 `:355`) | `:180-182` (claims over the pendings' current paths against `purge_taken`) | match — `purge_taken` arrives from the route (P5-7) |
| re-path only when a template is given AND the row's current path equals the template rendered as it is now (Q-8 `:733`) | `:118-123` (`rendered == current`) | match |
| second step `move` to the template rendered with the new value, collisions by C5 | `:124-128` (dest), `:183-187` (claims against `taken_keys - vacated`) | match — the `plan_pattern.py:73-81,143-144` house pattern, incl. the vacated-subtraction and the `already_there` slot (N-1) |
| invalid `field` → `ValueError` | `:170-171` | match |
| value validation: text ≤ 255 chars, no control chars (§9.4 `:615`); track/disc 1–99, year 1900–2100 ints | `:43-44` (ranges from `metadata.py:19-20`), `:46`, `:50-66` (bools rejected `:57`) | match |
| invalid template → `ValueError` (C6 `:176`) | `:173-174` (`naming_vocab.validate_template`) | match |
| "No execution, no DB writes" (mau.8 spec) | imports `:25-32` (pure modules only — `naming_vocab`, `paths`, `track_rows`, `metadata`, `models`, `copy_suffix`, `move.plan_move_params`, `plan_types`, `writer.SUPPORTED_EXTS`); no `fsops`, no sqlite, no `os`/`pathlib` mutation; N-3 notes the transitive import shape | match |
| beyond spec: an organised row the template cannot render with the new value → `invalid` (no steps) | `:129-131` | match — `UNIT_STATUSES` (`plan_types.py:19`) and its docstring (`:51-52`) name exactly this case; the preview refuses rather than leave the file under a stale path |
| beyond spec: case-only re-path keeps the plain name via the intermediate `via` | `:134` (`paths.is_case_only`), `:149-151` (`plan_move_params` computes `via`, `move.py:34-36`) | match — the move op's case-only house pattern (b8p.22) |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in organize_music-mau.8 and compare
   the code line by line.** [x] The mau.8 spec quotes C7, §6.3, §6.9,
   §14 Q-8, C5 and §9.3/§9.4; all read above and mapped against
   `plan_edit.py` in the table. Every spec rule has a match; the three
   beyond-spec additions (`invalid` on render failure, the case-only
   `via`, the vacated subtraction) are either named in the existing
   `plan_types` vocabulary or the reviewed `plan_pattern` house
   pattern. No deviation from the spec.
2. **Every state transition has a crash-matrix test (FaultyFs before
   and after each fs call) followed by recovery and assert_consistent,
   where the module performs disk changes.** [x, not applicable] The
   module performs no disk changes: its import list (`plan_edit.py:25-32`)
   holds no `fsops`, no `db`, no sqlite — everything it calls
   (`render_path`, `validate_template`, `plan_move_params`,
   `assign_suffixes`, `with_copy`, `path_key`, `is_case_only`) is pure
   string computation, and its 53 tests are fully in-memory (the test
   file contains no `tmp_path`, `FaultyFs`, `RealFs` or `monkeypatch`
   usage; 100% branch coverage on the module, probe below). The
   executors that will run these units each carry their committed
   crash matrices and were reviewed as mutation-path beads: `run_retag`
   and `recover_retag` (mau.4/mau.6; reviews `mau.5`, `mau.7` — the
   24-point and 58-point sweeps) and `run_move` (b8p.22;
   `test_recover_torn.py`). Nothing here to crash.
3. **No code path can replace or delete a library file:
   `tests/test_no_unsafe_calls.py` passes and you searched the diff
   yourself for rename/replace/unlink/remove/rmtree/move.** [x]
   `pytest tests/test_no_unsafe_calls.py` → **3 passed** (this run).
   Hand search of the diff's added `src/` lines (`git diff cb8d83b
   f45c18c -- src/ | grep -E 'rename|replace|unlink|remove|rmtree|
   shutil|os.remove'`) → 4 hits, none a filesystem call:
   `from dataclasses import dataclass, replace` (`plan_edit.py:23`, an
   immutable dataclass copy of the track metadata) and its call site
   (`:127`); the message string `"target already taken; renamed to …"`
   (`:153`) and the status literal `"renamed_copy"` (`:154`). The
   module makes no `os`/`pathlib` mutation call at all — it is string
   computation over DB row projections. I7 (`§10:515`) holds.
4. **Preconditions (path, size, mtime_ns, row_version) are checked
   before the first disk change.** [x] The planner makes no disk
   change; the preconditions live where the plan puts them. The retag
   op it plans re-checks the full precondition before its first disk
   change (`retag.py:87-114`: `os.stat` of the exact path, `size`,
   `mtime_ns`, row `status='present'` + `row_version`, plus parked
   freedom and free space) — reviewed in `mau.5`; the move op
   (b8p.22) does the same for `dst`; the batch job re-checks every
   `expect_row_version` at confirm (`PREVIEW_STALE`, §6.4 `:388-390`).
   The one preview-time obligation the plan puts on the planner —
   `parked` "fixed at preview time" (§6.3 `:355`) — is met: the C5
   resolution against `purge_taken` (`plan_edit.py:180-182`) is final
   in the unit.
5. **Errors are explicit and use the documented codes; no bare except,
   no `except: pass`, nothing swallowed.** [x] Whole-request failures
   raise `ValueError` with explicit messages (`:58`, `:61`, `:63`,
   `:66`, `:171`); per-row failures become units — `unsupported`
   (`:112`, a message naming the extension or the missing path) and
   `invalid` (`:131`, carrying the render error) — so the batch
   continues, mirroring `plan_pattern`. The module's only two `except`
   clauses are explicit `naming_vocab.InvalidTemplate` (`:121`,
   `:129`): the first documents why (a row the template cannot render
   is not organised, `:122`), the second keeps the reason in the unit
   message (`:130`) — neither swallows. `grep -nE 'except\s*:'` over
   the two files → 0; `tests/test_no_silent_except.py` → **4 passed**
   (this run).
6. **Tests were written first and cover the failure cases listed in
   organize_music-mau.8 (collision, precondition failed, crash at each
   step).** [x] All seven spec tests are present, in order: wma row →
   `unsupported` (`test_plan_edit.py:146-155`), same value →
   `unchanged` (`:158-166`), organised + repath → retag then move
   (`:169-184`), unorganised + repath → retag only (`:187-195`),
   collision → `renamed_copy` (`:198-210`), taken purge path →
   `-copy-1` (`:213-223`), invalid field → `ValueError`
   (`:226-229`). Beyond the spec's list: value-validation edges
   (`:235-293`), the unchanged semantics incl. fractional track
   numbers (`:299-356`), parked `-copy-2` and the suffixed-parking
   message (`:371-389`), C5 keeper between two rows (`:420-439`),
   destination occupied by an unchanged file (`:442-455`), render
   failures staying units (`:461-485`), shapes/order/determinism
   (`:491-529`). "Crash at each step" does not apply to a pure module
   (checklist item 2). Focused: `pytest tests/ops/test_plan_edit.py`
   → **53 passed** (this run). Process note: the PR is a single
   commit, so the red→green sequence is not auditable from history
   (same recorded caveat as `mau.2`, `mau.5` and `mau.7`); the
   coverage requirement is fully met.
7. **Files are <= 200 lines, typed signatures, no dead code.** [x]
   `plan_edit.py` is **195** lines (new file, under `new_max` 200; the
   test file's 529 lines are outside the `src/**/*.py` glob). Every
   function is annotated (`validate_value` `:50`, `_values_equal`
   `:69`, `_flat_unit` `:92`, `_classify` `:97-104`, `_finalize`
   `:140-142`, `plan_edit` `:160-168`, plus the `_Pending` fields
   `:85-89`). All eleven imports are used (`re` `:47`,
   `unicodedata` `:64`, `Sequence`/`Set` in the signature,
   `dataclass`/`replace` `:81`/`:127`, `naming_vocab` `:120`, `:174`,
   `:121`, `:129`, `paths` `:134`, `:136`, `TrackRow` `:104`,
   `MIN_YEAR`/`MAX_YEAR` `:44`, `FIELD_NAMES` `:40`,
   `MISSING`/`Field`/`Source` `:124`, `Claim`/`assign_suffixes`
   `:181`, `:185`, `plan_move_params` `:150`, `MOVE`/`PlannedStep`/
   `PlannedUnit` `:145`, `:151`, `:94`, `SUPPORTED_EXTS` `:106`);
   `RETAG` is in `__all__` and consumed by the tests. **100% branch
   coverage** on the module (the bead's own acceptance criterion;
   probe below) — no dead code.

## Probes (this run)

- **Branch-coverage probe** (`pytest tests/ops/test_plan_edit.py -q
  --cov=organize_music --cov-branch --cov-report=term`):
  `src/organize_music/ops/plan_edit.py` → **105 statements, 38
  branches, 0 missed, 100%**.
- **Quality gate** (branch `bd/organize_music-mau.9` at `origin/main`
  `ea74924`): `.venv/bin/ruff check .` → "All checks passed!";
  `.venv/bin/ruff format --check .` → "300 files already formatted";
  `.venv/bin/pytest -q` → **1440 passed, 2 skipped, 5 warnings in
  36.67 s**. Focused: `pytest tests/ops/test_plan_edit.py -q` →
  **53 passed**; guards `tests/test_no_unsafe_calls.py` → **3
  passed**, `tests/test_no_silent_except.py` → **4 passed**,
  `tests/test_import_boundaries.py` → **2 passed** (the three files
  together: 9 passed, this run).
- **Unsafe-call diff search**: `git diff cb8d83b f45c18c -- src/ |
  grep -nE 'rename|replace|unlink|remove|rmtree|shutil|os.remove'` →
  four hits, all non-filesystem: the `dataclasses.replace` import
  (`plan_edit.py:23`) and call (`:127`), the message string
  "renamed to" (`:153`) and the status literal "renamed_copy"
  (`:154`).
- **File-limit probe** (AGENTS_LOCAL settings new_max=200 /
  cap=300): `ops/plan_edit.py` 0 → **195** OK (new file, under
  `new_max`); the PR touches no other `src/` file.
- **Reviewed-files drift check**: `git diff f45c18c ea74924 --
  src/organize_music/ops/plan_edit.py tests/ops/test_plan_edit.py` →
  empty; the code reviewed is the code on main.

## Findings

None. No safety findings, no coverage gaps (the module is pure), no
plan deviations, no contract mismatches against the supporting
modules (every API call checked against the source cited above).

## Observations (non-blocking; not filed)

- **N-1** The case-only re-path claim reuses C5's `already_there`
  slot: `Claim(p.row.file_id, p.dest, p.row.bitrate_kbps, p.case_only)`
  (`plan_edit.py:185`). Semantically this is C5 rule 1 ("a file
  already at the target keeps it") applied case-insensitively: a
  case-only rename lands on a target whose collision key is the
  file's own, so the file counts as already there and keeps its name
  without a `-copy-N` — exactly the `plan_pattern.py:77` house
  pattern, pinned by
  `test_case_only_repath_keeps_the_name_and_sets_via`
  (`test_plan_edit.py:405-417`).
- **N-2** "Unchanged" is a normalised comparison: text after
  stripping, int fields by leading integer (so 3 equals `"3/12"`).
  Deliberate — it keeps a whitespace-only cosmetic difference from
  triggering a retag (and a purge-folder copy) — while a case
  difference does count as a change. Pinned by
  `test_fractional_track_number_equals_its_number`,
  `test_unparsable_track_number_is_a_change`,
  `test_text_equality_ignores_surrounding_space_only` and
  `test_case_difference_is_a_change` (`:299-338`). The inverse edge
  (the new value differs from the current tag only in surrounding
  whitespace → `unchanged`, the tag keeps its old whitespace) is the
  recorded semantics.
- **N-3** `from organize_music.ops.move import plan_move_params`
  (`plan_edit.py:30`) transitively pulls the db layer (`oplog_repo`,
  `files_write`) into `plan_edit`'s import graph. The module
  behaviourally performs no disk or DB I/O (item 3's evidence; the
  import-boundary test constrains the tag libraries only), and the
  shape is the reviewed house pattern (`plan_pattern.py:35` imports
  the same function). A future issue that wants the preview planners
  fully db-free would split `plan_move_params` out of `move.py`;
  out of scope here.

## Conclusion

All seven checklist items are ticked with the evidence above (the
crash-matrix item is not applicable to a pure module, with evidence);
the quality gate passes on the branch; the planner matches the plan's
C5/C6/C7/§6.3/§6.4/§6.9/Q-8 contract line by line, cannot replace or
delete a library file (it changes nothing at all), defers every
precondition to the reviewed executors, raises explicit errors, and
its committed tests cover the spec's full failure list at 100% branch
coverage. No findings were filed. The edit planner is approved as
implemented; Phase 5 may proceed to `organize_music-mau.10` (batch
runner: retag-then-move units), which consumes these units.
