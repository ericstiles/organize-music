# Review: Emptied-folder cleanup after commit (dnl.12)

Paired review of `organize_music-dnl.12` (emptied-folder cleanup after commit,
plan §6.6, catalogue id P4-5; PR #181, merged as `49e531d`, 2026-12-29).
Review target is the code on `origin/main` (`49e531d`) after the merge: the
diff adds `src/organize_music/ops/dirs.py` (90 lines), changes
`src/organize_music/ops/move.py` (227→220) and
`src/organize_music/ops/batch_runner.py` (210→227), adds a `"messages"` key to
`src/organize_music/ops/batch_handler.py` (:195), adds
`tests/ops/test_dirs.py` (171 lines, 13 tests) and extends
`tests/ops/test_batch_runner.py` (:703-743) and
`tests/ops/test_move.py` (:250-281, log handoff). All read line by line.

## Verdict

**APPROVE.** No safety findings: the new code path can only `rmdir` empty
directories through the injectable `FsOps` (invariant I7,
`WEB_UI_PLAN.md:515`); `tests/test_no_unsafe_calls.py` passes (3 passed, this
run) and a hand search of the diff finds zero filesystem-mutation calls
beyond the existing `rmdir_if_empty` delegation. One P3 coverage finding
(F-1) filed as `organize_music-9t6` (non-blocking). Every checklist item is
ticked below with evidence.

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (the same mismatch `dnl.4`,
`dnl.6`, `dnl.8` and `dnl.11.1` recorded).

## What the diff does

- `ops/dirs.py` (new): `cleanup_parents(root, rel_dir, fs)` (:28-51) calls
  `fs.rmdir_if_empty` on each folder from `rel_dir` up to (excluding) root;
  the first non-empty folder (the primitive's `False`) stops the walk
  silently, a raised `rmdir` error is logged at WARNING then stops (fcj
  carry-over, plan §6.2:335 "best effort, logged"), root is never removed;
  returns removed relative paths bottom-up. `kept_info_dir(root, rel_dir)`
  (:53-71) names the first folder that still exists when the walk walked up
  from `rel_dir`, if it holds entries and only info-suffix files
  (`.nfo`/`.txt`/`.m3u`, case-insensitive; hidden file, subdirectory, symlink
  or any other entry disqualifies — `_info_only` :78-89); `kept_message`
  (:73-74) formats the plan §6.6 line. Read-only: it never removes anything.
- `move.py`: `_cleanup_empty_dirs` (:172-181) now delegates to
  `cleanup_parents` (the P1-13 inline loop and the `logging` import are gone);
  the call site after `committed` is unchanged (`run_move` :54-55).
- `batch_runner.py`: `BatchResult` gains `messages: tuple[str, ...] = ()`
  (:66); `run_batch` keeps `kept_folders: dict[str, str]` (:90), calls
  `_collect_kept` (:115, def :154-159) for every committed move op —
  deduped by folder, first-kept order — and passes the tuple into the result
  (:147-149).
- `batch_handler.py`: the batch job result gains a `"messages"` key (:195).

## Mapping (spec item → code → status)

Sources compared: dnl.12 "What to do" (the plan sections quoted in the bead),
plan §6.6 "Emptied folders" row (`WEB_UI_PLAN.md:451`), plan §6.2 committed
row (`:335`), `WEB_UI_PLAN.md:515` (I7), and the `organize_music-fcj` note
(carry the WARNING log and the no-log-on-ENOTEMPTY invariant into
`cleanup_parents`).

| Contract item | Code | Status |
|---|---|---|
| "`rmdir_if_empty` after commit: only `os.rmdir`, which fails on any entry" | `cleanup_parents` `dirs.py:28-51` → `RealFs.rmdir_if_empty` (`protocol.py:76-77`) → `primitives.rmdir_if_empty` (`primitives.py:129-139`): `os.rmdir`, `ENOTEMPTY`/`EEXIST` → `False`, anything else re-raised | match |
| "call it from move after commit (replacing the inline best-effort code from P1-13)" | `move.py:54-55` (call site unchanged) → `_cleanup_empty_dirs` `move.py:172-181` → `cleanup_parents`; the inline loop is replaced, not duplicated | match |
| "stopping at the first non-empty folder or at root (never removes root)" | loop guard `dirs.py:40` (`parent != root and parent.is_relative_to(root)`); `False` → `break` `:46-47` | match |
| "returns removed relative paths" | `dirs.py:48-50` (bottom-up, `as_posix`) | match |
| "folders still holding `.nfo`, `.txt`, or `.m3u` stay and are listed in the batch result" | the folder stays (rmdir `False`, `dirs.py:46-47`); listed via `kept_info_dir` `dirs.py:53-71` + `kept_message` `:73-74` → `BatchResult.messages` `batch_runner.py:66` (`_collect_kept` :154-159) → job result `batch_handler.py:195` | match |
| fcj note: WARNING log on raised rmdir; no log on normal ENOTEMPTY | raised error: `dirs.py:43-45` (WARNING with path and error, then `break`); ENOTEMPTY `False`: silent `break` `:46-47`; both invariants pinned by `tests/ops/test_dirs.py:77` and `:95` and followed by the move-level tests (`test_move.py:250`, `:269`) | match (invariant carried) |
| "Never deletes files" (out-of-scope line) | only `rmdir` of empty directories; `test_no_unsafe_calls.py` → 3 passed; diff hand search (below) finds no mutation calls | match |
| "Art follows its audio (§6.8)" | N/A for this ticket: an art move is the same move op and empties its folder through the same cleanup; the art-unit gate is `dnl.10.3` | match (out of scope as stated) |

## Checklist (every item answered, with evidence)

1. **Compare the code with the plan sections quoted in dnl.12, line by
   line.** [x] All contract items mapped in the table above; every one
   matches, including the exact signature
   `cleanup_parents(root: Path, rel_dir: str, fs: FsOps) -> list[str]`
   (`dirs.py:28`), the three info suffixes (`dirs.py:25`), and the
   "Files" list (exactly the four src files + three test files touched).
   No rewrite needed.

2. **Every state transition has a crash-matrix test (FaultyFs before and
   after each fs call), followed by recovery and assert_consistent, where
   the module performs disk changes.** [x] Applicable: the module's disk
   changes are the `rmdir_if_empty` calls of `cleanup_parents`, and they run
   inside `run_move`/`run_batch`, so they are part of the fs call sequence
   the existing matrices sweep (probe below): the move shape makes 7 fs
   calls with call 7 = `rmdir_if_empty` — swept by
   `tests/ops/test_move.py:406-444` (crash before/after every index; content
   at exactly one location) and
   `tests/ops/test_recover_move.py:513-542` (every index → `recover_move` →
   `assert_consistent` → idempotent second pass → `assert_consistent`); the
   three-audio batch shape makes 19 calls with rmdirs at 7/13/19, call 19
   the only one that removes a folder — swept by
   `tests/ops/test_batch_runner_crash.py:171-200` (every index →
   `recover_all` → `assert_consistent` twice). Finding **F-1**: the module's
   own test file has no `FaultyFs` test and no matrix crashes mid
   multi-step chain (a crash between two successful rmdirs); behaviorally
   inert (post-commit, no DB state, `os.rmdir` atomic) → filed as
   `organize_music-9t6` (P3, non-blocking).

3. **No code path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand search of
   diff `49e531d` for
   `rename|replace|unlink|remove|rmtree|move`: every hit is prose,
   docstrings, the `removed` variable, test names, or the unchanged
   `fs.rmdir_if_empty` delegation — zero new filesystem-mutation calls in
   `src/`. The only primitive the new code invokes,
   `primitives.rmdir_if_empty` (`primitives.py:129-139`), is `os.rmdir`
   only and cannot remove a file. I7 (`WEB_UI_PLAN.md:515`) holds.

4. **Preconditions (path, size, mtime_ns, row_version) are checked before
   the first disk change.** [x] The diff does not touch the precondition
   logic (in `move.py` only `_cleanup_empty_dirs` and the `logging` import
   changed). `_planned` re-checks the source stat — size/mtime_ns
   (`move.py:76-81`) — and the row `status`/`row_version` (`:82-86`) before
   the op may transition to `intent`, whose mkdir/rename
   (`move.py:115-132`) is the first disk change; `_applied` re-verifies the
   destination's size/mtime (`:150-156`) before committing. Plan §6.4
   (`WEB_UI_PLAN.md:393-395`) holds.

5. **Errors are explicit with the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The diff adds exactly two
   `except`s, both `except OSError`: `dirs.py:43-45` (raised rmdir error →
   WARNING log naming the folder and the error, then `break` — the fcj
   carry-over; not swallowed) and `dirs.py:83-84` (`_info_only` scandir
   failure → `return False`, a documented read-only fallback, "gone
   underneath us: nothing to report" — see "Considered and not filed").
   `grep -c "except :"` over the diff → 0. Cleanup never changes the op's
   state (best-effort contract, plan §6.2:335), so no error code is needed
   from the new module.

6. **Tests were written first and cover the failure cases listed in
   dnl.12.** [x] dnl.12 note: "PROGRESS: tests written (tests/ops/test_dirs.py
   new; test_batch_runner.py message tests; test_move.py logger handoff) and
   failing RED"; PR #181 pastes the RED output (collection error: `No module
   named 'organize_music.ops.dirs'`; 2 batch-runner tests failed on the
   missing `messages` field). All four "Tests to write first" cases are
   present: `test_dirs.py:30` (nested empty chain removed up to the first
   non-empty parent), `:44` (root never removed), `:56` (info.nfo folder
   stays and is reported), `:67` (hidden file keeps the folder) — plus nine
   edge cases (`:77` raised error logged/stops, `:95` ENOTEMPTY silent,
   `:107` root-level file, `:118` every suffix, `:127` uppercase, `:135`
   real file disqualifies, `:146` subdirectory disqualifies, `:155`
   walk-up reporting, `:165` None at root), the four batch message tests
   (`test_batch_runner.py:703,715,725,736`) and the two move-level log
   handoffs (`test_move.py:250,269`). The move-domain cases (collision,
   precondition failed, crash at each step) remain covered by the pre-
   existing suite (reviewed in `dnl.11.1` item 6).

7. **New files are 200 lines or fewer, signatures typed, no dead code.**
   [x] The one new src file, `dirs.py`, is 90 lines (≤ `new_max` 200).
   `move.py` 227→220 (shrinks), `batch_runner.py` 210→227 (+17, under the
   ratchet `max(10%, 15)` = 21 of its 210 lines on origin/main and under the
   300 cap), `batch_handler.py` 196→197; `test_dirs.py` (171) is outside the
   `src/**/*.py` glob. `scripts/check_repo_rules.py` → exit 0 (this run).
   All signatures typed (`dirs.py:28,53,73,78`; `batch_runner.py:154`).
   No dead code: every `__all__` symbol is imported (`move.py:19`,
   `batch_runner.py:28`) and `INFO_SUFFIXES` is used at `dirs.py:74,88`.

## Probe (this run, `/tmp/probe_dnl13.py`)

A `RecordingFs` over `RealFs` prints the clean-run fs call sequence:

```
move ("a/one.mp3" -> "a/new/one.mp3") final state: committed
  1: entry_exists   2: same_device   3: mkdir_one
  4: rename_noreplace  5: fsync_dir  6: fsync_dir
  7: rmdir_if_empty        <- the dnl.12 cleanup call (returns False)

batch (3 units a/N.mp3 -> b/N.mp3) result: succeeded=3 messages=()
  per unit: entry_exists, same_device, [mkdir_one], rename_noreplace,
            fsync_dir, fsync_dir, rmdir_if_empty   (19 calls total)
  call 19: rmdir_if_empty returns True (folder 'a' removed afterwards)
```

So every index of the three existing matrices (checklist item 2) includes a
cleanup `rmdir` call, and the batch matrix's sweep includes a crash at the
one rmdir that actually removes a folder.

## Quality gate

This run (repo at `origin/main` `49e531d` + this review's doc):
`ruff check .` → All checks passed; `ruff format --check .` → 259 files
already formatted; `pytest -q` → **1217 passed, 2 skipped, 5 warnings**.
`tests/test_no_unsafe_calls.py` → **3 passed**.
`scripts/check_repo_rules.py` → exit 0. (PR #181 reported 1217 passed,
2 skipped at merge time — identical.)

## Findings

**F-1 (P3, non-blocking — filed as `organize_music-9t6`, linked
discovered-from dnl.13).** The new module's own test file
(`tests/ops/test_dirs.py`) carries no `FaultyFs` test: all 13 tests run
`RealFs` or `_RmdirErrorFs` (a plain `OSError(EIO)` raiser, :22-25). The
cleanup walk's `rmdir` calls are swept only through the op-level matrices
(`test_move.py:406-444`, `test_recover_move.py:513-542`,
`test_batch_runner_crash.py:171-200`), and none of them crashes mid
multi-step chain — their measured sequences contain at most one rmdir that
removes a folder (probe above). A crash between two successful rmdirs is
behaviorally inert: the walk is post-commit, touches no DB state, and
`os.rmdir` is atomic, so it leaves empty folders behind that recovery and
`assert_consistent` already tolerate (the batch matrix proves the
pattern for the single True rmdir). Coverage gap, not a behavior bug;
non-blocking, does not block `organize_music-dnl.16` (end-of-phase review).

## Considered and not filed

- **`kept_info_dir` lacks the `is_relative_to(root)` guard that
  `cleanup_parents` has** (`dirs.py:40` vs `:66`): unreachable — an op's
  `expect_path` is a validated relative path (`paths.py` `validate_relative`
  rejects absolute paths, `..` and empty segments), so `root / rel_dir` can
  never escape the root; the `cleanup_parents` guard is belt-and-braces. If
  a future caller ever passed unvalidated input, `kept_info_dir` could walk
  up to `Path("/")` and loop — noted, but the engine cannot produce such
  input.
- **`_info_only`'s `except OSError` returns `False` without logging**
  (`dirs.py:83-84`): it is a read-only report check, and a folder that
  raced away or became unreadable is legitimately "nothing to report" (the
  code comment says so); the worst outcome is one missing line in the batch
  report. The plan mandates a WARNING for the raised *rmdir* error only
  (satisfied, `dirs.py:44`).
- **`kept_message` lists all three suffixes even when the folder holds only
  one** (`dirs.py:74`): plan §6.6:451 prescribes no wording; the line names
  the folder and the info-file policy.
- **The web jobs page does not (yet) render `messages`**: the ticket's
  "What to do" scope ends at "collect ... into the BatchResult message list"
  (done), and the job result carries the key (`batch_handler.py:195`);
  rendering batch-result details is P4-6/6tj territory — not a defect of
  this PR.
