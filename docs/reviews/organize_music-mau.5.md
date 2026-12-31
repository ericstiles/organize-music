# Review: the retag operation (mau.4, ops/retag.py)

Paired review (catalogue P5-3-R) of `organize_music-mau.4` —
`src/organize_music/ops/retag.py`: the retag operation (copy, tag, park,
swap), with its DB half `src/organize_music/db/files_write_retag.py`.
Review target: `origin/main` at review time (`2ef8a7d`), i.e. the code as
merged in PR #205 (branch `bd/organize_music-mau.4`, commits `db4ee36`
feat + `7888a9b` the review-fix refactor from `organize_music-xnf`, merged
2026-12-31). The PR adds exactly four new files, 952 insertions / 0
deletions: `ops/retag.py` +200, `db/files_write_retag.py` +69,
`tests/ops/test_retag.py` +499, `tests/db/test_files_write_retag.py` +184 —
all read line by line. The original review of the PR (by Opus 5.5) rejected
it on one point (file-limit growth of `db/files_write.py`, 133 > 97
allowed); `organize_music-xnf` fixed it by moving the row update into the
new `db/files_write_retag.py`, and this review checks the code as it now
stands on `main`.

## Verdict

**APPROVE.** The operation matches the plan §6.3 state table and the mau.4
spec line by line; every state transition that performs disk changes is
covered by the crash matrix (24 points: before and after each of the 12
FsOps calls) asserting the plan's disk invariants; no code path can replace
or delete a library file (the guard test passes and the diff's only
filesystem mutation calls are the two no-replace renames); preconditions are
checked before the first disk change; errors use the documented §8 codes
with explicit details and nothing is swallowed; all the failure cases the
spec lists have dedicated tests; and both new files sit at/below the file
limit (200 = `new_max`, 69). Quality gate green. No findings require new
issues; three non-blocking observations are recorded at the end. No safety
findings: nothing here blocks the rest of Phase 5 (mau.6, mau.8).

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch
`dnl.4`, `dnl.6`, `8su.6`, `dnl.8` and `mau.2` recorded).

## What the module does (and how it maps to the plan and the spec)

Sources compared line by line:

- Plan §6.3: `docs/WEB_UI_PLAN.md:349-381` (params bullets `:350-358`; the
  planned→intent→staged→parked→applied→committed table `:360-366`; the
  recovery table `:368-377` — P5-4, out of scope here).
- Plan §6.5 durability: `WEB_UI_PLAN.md:423-439` (fsync rules `:426-427`).
- Plan §6.9 purge folder layout: `WEB_UI_PLAN.md:484-504`.
- Plan §10 invariants: `WEB_UI_PLAN.md:506-517` (I7 `:515`, I9 `:517`).
- Plan §11 test strategy: `WEB_UI_PLAN.md:650-668` (crash matrix
  `:655-661`).
- mau.4 spec (the bead): the spec block quoted in
  `bd show organize_music-mau.4` (state table, params, verification
  failure → `discard_temp` + `INTERNAL`, the `update_after_retag`
  compare-and-set, and the six "tests to write first" cases).
- Supporting modules (unchanged by the PR, read for API verification):
  `ops/states.py` (the retag transitions `:24-28`), `ops/oplog_repo.py`
  (`transition` `:127-164`), `fsops/primitives.py`
  (`rename_noreplace` `:61-103`, `copy_new` `:144-158`, `discard_temp`
  `:161-175`), `fsops/space.py` (`require_free` `:28-43`),
  `tags/writer.py` (reviewed in `mau.2`), `db/files_write.py`
  (`update_path` CAS `:73-82`), `errors.py` (`ErrorCode` `:28-43`).

Mapping (plan/spec item → code → status):

| Contract item | Code | Status |
|---|---|---|
| params = `{path, tmp, parked, parked_dirs, before, after, expect_audio_hash, tmp_size, tmp_mtime_ns}` (`§6.3:350-351`) | `plan_retag_params` `retag.py:27-50` (all nine keys `:40-50`) | match — verbatim key set |
| `tmp` is `work_dir/tmp/op-<id>.<ext>` (`§6.3:352`) | `retag.py:42` (built as `tmp/op-{op_id}.{ext}`), resolved against `ctx.work_dir` in `_locs` `:76` | match |
| `parked` is `purge_dir/<path>` with `-copy-N` (C5), fixed at preview time; run only verifies it is free, else `PRECONDITION_FAILED` (`§6.3:353-355`, mau.4 spec) | `_locs` `retag.py:77` (`ctx.purge_dir / parked`); the freedom check `:97-99` (`ctx.fs.entry_exists` → `_fail(..., "PRECONDITION_FAILED")` `:99`) | match — the suffix itself is the planner's job (P5-5, mau.8); the test supplies `with_copy(rel, 1)` for the second edit (`test_retag.py:163`) |
| `parked_dirs` lists the purge sub-folders created (`§6.3:356`) | computed in `_planned` via `_missing_purge_dirs` `:100`, `:182-189` (top-most first, read-only `Path.exists` walk); created in `_staged` `:146-147` | match — same shape as move's `created_dirs` (`move.py:112`, `:202-210`) |
| planned: precondition check (`§6.3:362`) | `_planned` `:87-101` calls `_precondition_holds` `:104-114`: `os.stat` of `expect_path` (`:107`, `FileNotFoundError` → False `:108`), `size`/`mtime_ns` (`:110`), row `status='present'` and `row_version` (`:112-114`) | match |
| planned: free space ≥ file size + 256 MiB reserve (`§6.3:362`) | `require_free(ctx.work_dir, op.expect_size)` `:91-93`; `fsops/space.py:28-43` (`RESERVE_BYTES = 256 MiB` `:20`, `free < needed + reserve` → `OUT_OF_SPACE`); the tmp lives in `work_dir` (`§6.5:431-433`), so its volume is the one that must hold the copy | match — checked read-only before any disk change |
| planned (spec addition): unsupported ext → `UNSUPPORTED_FORMAT` (mau.4 test list) | `_ext` not in `SUPPORTED_EXTS` → fail `:95-96`, before any disk change | match |
| intent: `copy_new(path, tmp)`; fsync (`§6.3:363`, `§6.5:426`) | `:120-121` — `copy_new` (`primitives.py:144-158`, `O_EXCL` `:150`, fsyncs its output `:156`) + `fsync_dir(tmp.parent)` `:121` | match |
| intent: write `after` with `tags/writer` (`§6.3:363`) | `write_fields(tmp, _ext(op), op.params["after"])` `:122` — the reviewed writer (`mau.2`), called on the op's own tmp, never a library file | match |
| intent: fsync after the tag write (`§6.5:426`) | `fsync_file(tmp)` + `fsync_dir(tmp.parent)` `:123-124` | match |
| intent: re-read — fields equal `after` (mau.4: verification) | `read_fields(tmp)` `:130`; per-field comparison with the spec's None semantics `:131-134` (`got in (None, "")` when the target is None, exact equality otherwise) | match — a mismatch fails the op (next row) |
| intent: audio hash of `tmp` equals `expect_audio_hash` (I9, `§10:517`) | `audio_hash(tmp, _ext(op))` `:135`, compared at `:136-137` | match |
| Verification failure → `discard_temp(tmp)`, op `failed INTERNAL`, detail says which check, original untouched (mau.4 spec) | `discard` closure `:126-128` (`discard_temp` is bound to `work_dir/tmp` with the `op-\d+` name guard, `primitives.py:161-175`); the two details: `"field {field!r} mismatch after tag write"` `:134`, `"audio hash mismatch after tag write"` `:137` | match — tested for both failure classes |
| intent: record tmp size and mtime (`§6.3:363`) | `os.stat(tmp)` → `tmp_size`/`tmp_mtime_ns` in params, transition to `staged` `:138-140` | match |
| staged: `mkdir_one` each missing purge sub-folder; `rename_noreplace(path, parked)`; fsync both dirs (`§6.3:364`) | `:146-150` (`mkdir_one` loop `:146-147`, rename `:148`, `fsync_dir` of both parents `:149-150`), transition `:151` | match |
| parked: `rename_noreplace(tmp, path)`; fsync dir (`§6.3:365`) | `:157-158`, transition `:159` | match |
| applied: stat `path` equals the tmp size and mtime; re-read tags; DB: size, mtime, raw tags, fields (source `tag`), hash stamp (same hash), `row_version+1`, op `committed` (`§6.3:366`) | stat + mismatch → `needs_attention` `:165-172`; `read_tags(path).tags` / `read_fields(path)` `:174`; `update` closure → `update_after_retag` `:176-177`; `transition(..., "committed", extra=update)` `:179` | match |
| commit CAS: same compare-and-set rules as `update_path` (mau.4 spec) | `files_write_retag.py:63-69`: `WHERE file_id = ? AND row_version = ? AND status = 'present'` + `rowcount == 0` → `StaleRow` — the same guard shape as `update_path` (`files_write.py:75-82`); the UPDATE never changes `audio_hash` (the same hash re-stamped: `hash_size`/`hash_mtime_ns` = fresh size/mtime, `files_write_retag.py:57-58`), exactly the plan's "hash stamp (same hash)" | match — one documented location change (below) |
| One transaction: state change + row update commit together; a guard mismatch leaves both untouched | `oplog_repo.transition` `:151-162` — `extra` runs in the transaction, any raise rolls back, mirror not touched | match — inherited from the reviewed oplog repo |
| Docstring deviation: the plan/spec names the DB helper `db/files_write.update_after_retag`; the PR (after the xnf review fix) put it in a new `db/files_write_retag.py` | `files_write_retag.py` (69 lines); `files_write.py` stays 82 lines = its base size | accepted — the original review demanded it (file limit: 133 > 97 allowed); content is otherwise exactly the spec |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in organize_music-mau.4 and compare the
   code line by line.** [x] Plan §6.3 (`WEB_UI_PLAN.md:349-381`) and §6.9
   (`:484-504`) mapped against `ops/retag.py` + `db/files_write_retag.py` in
   the table above. All nine params keys, all five table rows, the
   verification-failure rule and the compare-and-set match. The only
   deviation from the spec is the documented location change of
   `update_after_retag` (spec: `db/files_write.py`; merged:
   `db/files_write_retag.py`) — it was the original reviewer's own demand
   (file limit), and the CAS rules are unchanged
   (`files_write_retag.py:63-69` vs `files_write.py:75-82`).
2. **Every state transition has a crash-matrix test (FaultyFs before and
   after each fs call) followed by recovery and assert_consistent, where the
   module performs disk changes.** [x, scoped] `test_retag_survives_a_crash_at_every_point`
   (`test_retag.py:463-499`) sweeps **before and after each of the 12 FsOps
   calls** the happy path makes (probe this run: `count_calls` → 12 calls —
   `entry_exists`, `copy_new`, 2×`fsync_dir` around the write, 2×`mkdir_one`,
   2×`rename_noreplace`, 3×`fsync_dir` — i.e. **24 crash points**), and at
   every point asserts the plan's disk invariants verbatim from the mau.4
   spec: the original's content sits at exactly one of `{path, parked}`
   (`:483-491`) and the library path never holds a partial file
   (`:492-499`). Scope note: the "followed by recovery and assert_consistent"
   half of the boilerplate does not apply to this slice — mau.4 says
   "Out of scope: No recovery (P5-4)" and the plan puts retag recovery in
   its own issue, `organize_music-mau.6` (Retag recovery), which is blocked
   on this review; the mau.4 spec's own test list (quoted in the bead)
   names exactly the at-rest invariant matrix that is implemented. A torn
   `write_fields` (mutagen I/O, not an FsOps call) is the one disk action
   `FaultyFs` cannot inject; by plan §6.5:436-438 a partial temp is "never
   trusted: verified or discarded" and the plan's recovery table
   (§6.3:370-371) handles it in mau.6 — recorded as observation N-2.
3. **No code path can replace or delete a library file:
   `tests/test_no_unsafe_calls.py` passes and you searched the diff
   yourself for rename/replace/unlink/remove/rmtree/move.** [x]
   `pytest tests/test_no_unsafe_calls.py` → **3 passed** (this run; it
   greps all of `src/organize_music` outside `fsops/`). Hand grep of all
   four PR files for `rename|replace|unlink|remove|rmtree|move` → the only
   hits are the two `ctx.fs.rename_noreplace` calls (`retag.py:148`, `:157`)
   — the sanctioned no-replace primitive (`primitives.py:61-103`:
   `lexists` pre-check `:72-73`, `RENAME_NOREPLACE`/`RENAME_EXCL`, raises
   `DestinationExists`, **no fallback to a replacing rename**). The only
   deletion-capable primitive the op uses is `discard_temp`
   (`retag.py:127`), which unlinks only a `work_dir/tmp/op-<digits>` name
   (`primitives.py:161-175`). Invariant I7 (`§10:515`) holds.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before
   the first disk change.** [x] `_planned` (`retag.py:87-101`) runs the
   precondition first: `os.stat` of `expect_path` (path, `:107`), size and
   `mtime_ns` (`:110`), row `status='present'` + `row_version`
   (`:112-114`); the following checks (`require_free` `:91`, ext `:95`,
   parked freedom `:98`) are all read-only, and the first disk change of the
   op is `copy_new` in `_intent` (`:120`). A failed precondition fails the
   op with `PRECONDITION_FAILED` before anything is copied or parked
   (`test_retag.py:363-378`, `:381-394`) and flips the row to `changed`
   only when the file itself changed on disk (`_fail(mark_changed=True)`
   `:90`, `:192-200`).
5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The five codes the op emits —
   `PRECONDITION_FAILED` (`retag.py:90`, `:99`), `OUT_OF_SPACE`
   (`:93-94`, carried from `require_free`), `UNSUPPORTED_FORMAT` (`:96`),
   `INTERNAL` (`:128`), `NEEDS_ATTENTION` (`:171`) — are all members of
   `errors.ErrorCode` (`errors.py:33`, `:38`, `:35`, `:43`, `:40`), the
   documented §8 taxonomy. The `INTERNAL` details name the failed check
   (`:134`, `:137`), as the spec requires. The module contains exactly two
   `except` clauses, both explicit and converting, not swallowing:
   `except AppError` (`:93` → failed op) and `except FileNotFoundError`
   (`:108` → precondition False). `grep -nE 'except\s*:'` over the four PR
   files → 0; `except: pass` → 0. The one `except Exception` in the PR is
   in the crash-matrix test (`test_retag.py:480-481`) and re-raises
   (`# noqa: BLE001`) — a non-crash error is a real bug there, not a
   swallow.
6. **Tests were written first and cover the failure cases listed in
   organize_music-mau.4 (collision, precondition failed, crash at each
   step).** [x] Every case in the spec's "tests to write first" list has a
   dedicated test: happy path parks byte-identical original and updates the
   row (new artist, source `tag`, same hash) `test_retag.py:245-275`; second
   edit parks `-copy-1` with nothing overwritten `:278-298`; corrupting
   writer → failed `INTERNAL`, tmp discarded, original untouched `:306-331`
   (plus the field-divergence sibling `:334-355`); precondition mismatch →
   failed before any copy `:363-378` (plus stale-row-version `:381-394` and
   the spec-adjacent `OUT_OF_SPACE` `:397-415`); unsupported ext →
   `UNSUPPORTED_FORMAT` `:418-430`; collision (parked occupied) →
   `PRECONDITION_FAILED` with the plan stale, row left `present`
   `:433-449`; crash at each step → the 24-point matrix `:463-499`. The DB
   half has five unit tests (`tests/db/test_files_write_retag.py:85-184`):
   happy update + version bump, NULL-for-None field, stale version →
   `StaleRow` leaving the row, non-`present` row → `StaleRow`, gone row →
   `StaleRow`, plus the commits-nothing rollback assertion
   (`:114-119`). Process note: the PR is two commits (`db4ee36`,
   `7888a9b`) with tests and code in the first, so the red→green sequence is
   not auditable from history (same recorded caveat as `mau.2`); the
   coverage requirement is fully met.
7. **Files are <= 200 lines, typed signatures, no dead code.** [x] File
   limit probe (this run, mirroring the AGENTS_LOCAL settings new_max=200 /
   cap=300 / 10% / 15): `ops/retag.py` = **200** lines (new file, at
   `new_max`, OK), `db/files_write_retag.py` = **69** (new file, OK),
   `db/files_write.py` = 82 = its base size on the merge base (the xnf fix
   resolved the original 133 > 97 violation; it no longer appears in the
   diff). `scripts/check_repo_rules.py` (CI cap check) → exit 0, no output.
   Every signature in both new modules is annotated (incl. the inner
   `discard(detail: str) -> Operation` `retag.py:126` and
   `update(conn: object) -> None` `:176`). No dead code: all 16 imports in
   `retag.py` are used; `params["before"]` is not read by `run_retag` but is
   part of the plan's params contract (`§6.3:350`) — undo reads it
   (§6.7:456-459) and the future recovery may — so it is carried
   deliberately, not orphaned.

## Probes (this run)

- **File-limit probe** (`/tmp/filelimit_probe.py`, run with
  `.venv/bin/python`): base = the PR's merge base (`3b26f97`); verdict for
  every `src/**/*.py` in the diff: `files_write_retag.py` 0→69 OK (new),
  `retag.py` 0→200 OK (new, exactly `new_max`); `files_write.py` absent
  from the diff (82 = base, the xnf fix restored it). Exit 0.
- **Crash-point probe** (`/tmp/crashpoints_probe.py`, mirroring the test's
  autouse `_stub_space_check` — this sandbox's `/tmp` holds < 256 MiB free,
  which the real `require_free` would refuse): the happy path makes **12**
  FsOps calls → **24** crash points (before+after each) are swept by
  `test_retag_survives_a_crash_at_every_point`.
- **Quality gate** (branch at `origin/main` `2ef8a7d` + this review's doc):
  `.venv/bin/ruff check .` → "All checks passed!";
  `.venv/bin/ruff format --check .` → "292 files already formatted";
  `.venv/bin/pytest -q` → **1336 passed, 2 skipped, 5 warnings in
  28.27 s**. Focused: `pytest tests/ops/test_retag.py
  tests/db/test_files_write_retag.py` → 17 passed;
  `pytest tests/test_no_unsafe_calls.py` → 3 passed.
- **Unsafe-call diff search**: `grep -nEi 'rename|replace|unlink|remove|
  rmtree|shutil.move|os.remove'` over the four PR files → only
  `retag.py:148` and `:157` (the two `ctx.fs.rename_noreplace` calls);
  0 hits in `files_write_retag.py` and both test files.
- **CAS equivalence**: `files_write_retag.py:63-67` (`WHERE file_id = ?
  AND row_version = ? AND status = 'present'`, `rowcount == 0` →
  `StaleRow`) read side by side with `files_write.py:75-82` (same guard for
  the non-park branch of `update_path`) — identical compare-and-set rules;
  and the `extra`-raises-rollback path is the shared
  `oplog_repo.transition` (`oplog_repo.py:151-162`) that the reviewed move
  op uses identically (`move.py:165-170`).

## Observations (non-blocking; not filed)

- **N-1** `update(conn: object)` (`retag.py:176`) annotates the connection
  as `object` rather than `sqlite3.Connection`. It matches the reviewed
  move op verbatim (`move.py:165`), so it is a house pattern, not a
  regression; `extra` is typed `Callable[[sqlite3.Connection], None]`
  (`oplog_repo.py:133`) and sqlite calls on `object` would fail loudly at
  the moment they happen. Cosmetic; a `sqlite3.Connection` annotation would
  be slightly stronger but is out of scope for a review.
- **N-2** A crash mid-`write_fields` (mutagen's direct file I/O, which
  `FaultyFs` cannot intercept — it dispatches only the nine FsOps names,
  `tests/support/faulty_fs.py:61-73`) leaves `tmp` partially written with
  the op in `intent`. That is the plan's designed state: a partial temp is
  "never trusted" (§6.5:436-438) and the recovery table
  (§6.3:370-371) discards it and fails the op retryable — i.e. it belongs
  to `organize_music-mau.6` (Retag recovery), which is blocked on this
  review. Likewise, a raw mutagen error from `read_fields` on a corrupt tmp
  (`retag.py:130`) or `read_tags` in `_applied` (`:174`) propagates with
  the op left non-terminal and the original untouched — recoverable by the
  same mau.6 table, and no library content is ever lost or duplicated
  (invariant 1 of the matrix holds at rest either way).
- **N-3** `plan_retag_params` builds `tmp/op-N.` (trailing dot) when the
  name has no extension (`retag.py:39-42`). Unreachable in practice: an
  extension-less file fails `UNSUPPORTED_FORMAT` in `_planned`
  (`retag.py:95-96`) before any `tmp` is created, and the planner (mau.8)
  only proposes supported extensions. Cosmetic.

## Conclusion

All seven checklist items are ticked with the evidence above; the quality
gate passes on the branch; no finding rises to a filed issue and there are
no safety findings. The retag operation is approved as implemented: it
cannot replace or delete a library file, it is crash-safe at rest under the
plan's invariants, and its remaining work (recovery, planner) is already
ticketed (mau.6, mau.8) and correctly blocked on this review. Phase 5 may
proceed.
