# Review: Art-follows-audio planner (dnl.7)

Paired review of `organize_music-dnl.7` (the pure art-follows-audio planner,
PLAN §6.8/§6.9, P4-2b: `src/organize_music/ops/plan_art.py` plus
`tests/ops/test_plan_art.py`; PR #166, squashed commit `658d611`, merged
2026-12-26). The review target is the code as it is on `origin/main` at review
time (`658d611`, the tip). The diff `33778e7..658d611` adds exactly two new
files (780 insertions / 0 deletions: `plan_art.py` +200, `test_plan_art.py`
+580) and touches no existing file — all read line by line. Catalogue id
P4-2b-R.

## Verdict

**APPROVE WITH FINDINGS.** The module is pure (no disk access, no DB writes;
`tests/test_no_unsafe_calls.py` → 3 passed; hand search of the diff → zero
filesystem mutation calls), 100% branch coverage holds (100 stmts, 34
branches, 0 partial, this run), and all six required test cases are present
and written first (PR #166 pastes the RED run). Three findings are filed as
new issues (none rewrites dnl.7): **F-1 (P2, blocks the next phase, dnl.10)**
— a case-only cross-folder rename of a folder's audio is miscounted as the
folder emptying, so the art is purged (or needlessly case-moved) although no
audio left the folder; **F-2 (P3, non-blocking)** — purged units join the C5
claim set and can steal the keeper slot from a sibling; **F-3 (P3, blocks
dnl.14)** — the 6u5-fixed `PlanStep` docstring ("the preview carries these
three keys only … the route recomputes") now contradicts the purge step,
whose `dst_root: 'purge'` is the only encoding of the purge intent.

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (same mismatch `dnl.4`, `dnl.6`
and `8su.6` recorded).

## What the module does (and how it maps to the plan and the contract)

Sources compared line by line:

- Plan §6.8: `docs/WEB_UI_PLAN.md:466-482` (when: batch leaves no audio in F;
  where: majority destination, ties to first in sort order; never at the
  root; collision: byte-identical → purge mirror, different → `-copy-N`;
  ordering: art after its audio, skipped if any of it failed; art excluded
  from Duplicates/search/tag editing; undo moves art back).
- Plan §6.9: `docs/WEB_UI_PLAN.md:484-504` (purge folder mirrors the library
  layout; never deleted; never overwritten, `-copy-N` at run time; what goes
  there; never scanned).
- dnl.7 spec (the bead): the `plan_art(audio_units, folder_audio_counts,
  art_rows, taken_keys, identical) -> list[PlannedUnit]` signature, the
  verbatim rules, "art units carry status ok or renamed_copy and are ordered
  after the audio units", out-of-scope "No execution (P4-4)".
- The PR's six design decisions (PR #166 "Design decisions to check"): total
  function; purged `proposed` echoes the original path with `dst_root` as the
  source of truth (plus the downstream note for P4-4); vacated keys mirroring
  `plan_pattern`; exact-folder comparison for "leaving F"; empty-folder
  vacuity; `identical` consulted only for moving art.

Mapping (plan/spec item → code → status):

| Contract item | Code | Status | |
|---|---|---|---|
| Signature `plan_art(audio_units, folder_audio_counts, art_rows, taken_keys, identical) -> list[PlannedUnit]` | `plan_art.py:169-175` | match, verbatim | |
| "Art in folder F moves only if the batch leaves no audio in F" (`folder_audio_counts[F]` == units leaving F; audio outside the batch still counts) | `_flows` `plan_art.py:65-89` (`leaving`, `total`) and `_empties` `:92-94` | match **except** case-variant folder strings are treated as different folders (`:74-78`, `:81-87`) — **F-1** | |
| Units that cannot move, or that rename within F, still occupy F | `:72-77` (only `_MOVING` statuses with a `proposed` count; `src == dst` skipped) | match | |
| Destination = folder receiving the most of F's audio; ties to the first path in sort order | `:85-87` (`sorted(arrivals.items(), key=(-count, folder))`) | match (case-variant twins split the count — F-1) | |
| "The art keeps its filename, sanitised" | `:139` (`{dest_folder}/{_basename(current)}`) then `:140-143` (`validate_relative`; unsafe → per-row `invalid`) | match — validation plays the "sanitised" role; the basename comes from an existing on-disk file, and an unsafe rendering fails the row explicitly instead of being rewritten | |
| "Art directly in the library root, a folder with no owner, never moves" | `:134-135` (`_stay` with "art at the library root never moves"); the root (`''`) is the no-owner folder | match | |
| Byte-identical art at the destination → one move step into the purge folder at the original relative path (§6.9), never deleted | `_classify` `:145-146` (`identical` → `_Pending(..., True)`); `_finalize` `:150-161` (`plan_move_params(current, current)` + `dst_root: 'purge'`; one `MOVE` step; `proposed` echoes `current`) | match (§6.9's run-time `-copy-N` in the purge folder is the executor's job, dnl.10) — but see **F-3** on how the step must reach the executor | |
| Different art → `-copy-N`, as in C5 | `:198-199` (`assign_suffixes(claims, taken_keys - vacated)`) | match **except** purged units ride along in the claims — **F-2** | |
| Keys the batch's moves vacate are subtracted; a case-only rename vacates nothing | `:191-194` (audio) and `:144` (moving art), with `is_case_only` | match (mirrors `plan_pattern.py:114-117`) — note the module uses case-insensitive key semantics here but case-sensitive folder equality in `_flows` (F-1) | |
| Art units carry status `ok` or `renamed_copy` | `_finalize` `:162-166`; staying rows yield `unchanged`, no recorded path `unsupported` (`:123-131`), invalid destination `invalid` (`:142-143`) — all in `UNIT_STATUSES` (`plan_types.py:19`) | match (the spec's phrasing is read as describing the units that move; PR #166 decision 1) | |
| Ordering: art runs after its folder's audio; input order preserved | `:195-200` (result follows input order); the route appends after the audio units (module docstring `:22-23`) | match at planning level; the run-time rule "skipped if any of those audio units failed" (PLAN §6.8 `:480-481`) is the batch runner's, and dnl.10's spec states it verbatim | |
| No execution (P4-4), pure module | imports `plan_art.py:33-42` all pure (`FileRow` is frozen data; `plan_move_params` is a pure string function, `move.py:27-37`) | match | |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in dnl.7 and compare the code line by
   line.** [x] Plan §6.8 (`WEB_UI_PLAN.md:466-482`) and §6.9 (`:484-504`)
   mapped against `plan_art.py` in the table above, including the PR's six
   design decisions; the bead's verbatim rules and signature match. Three
   findings filed: **F-1** (P2, `organize_music-5wj`), **F-2** (P3,
   `organize_music-zqg`), **F-3** (P3, `organize_music-5m4`).
2. **Every state transition has a crash-matrix test (FaultyFs before and
   after each fs call) followed by recovery and assert_consistent, where the
   module performs disk changes.** [x] N/A: the module performs no disk
   changes (pure). Evidence: the diff adds exactly two files; `plan_art.py:33-42`
   imports no filesystem or DB module (the `move` import is
   `plan_move_params`, a pure string function, `move.py:27-37`);
   `test_plan_art.py:11-21` imports no fault injection — the tests are plain
   "data in, units out". The state transition that does disk work (the move
   op) already has its crash-matrix suite (phase 1, unchanged by this diff).
3. **No code path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand search of
   the full diff `33778e7..658d611` for
   `rename|replace|unlink|remove|rmtree|move|delete` → every hit is prose, a
   status string (`renamed_copy`), the `MOVE = "move"` constant
   (`plan_types.py:16`), or the `plan_move_params` import
   (`plan_art.py:40`) — a pure function. Zero `os.*`/`shutil.*`/`fs.*`
   mutation calls in the diff.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before the
   first disk change.** [x] N/A at preview time: no disk change in this
   module; the check is the executor's job. Evidence: the move op performs it
   before its first rename (`move.py:69-80`: `os.stat` size and `mtime_ns`,
   row `status` and `row_version`; destination checks `:82-91`), and dnl.10's
   handler spec re-checks every `expect_row_version` after the route
   persists the draft.
5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The module contains exactly
   **one** `except` — `plan_art.py:142`: `except InvalidPath as exc:` —
   converted into an `invalid` unit carrying `str(exc)` as its message
   (`:143`); the rest of the batch plans around it.
   `grep -cE 'except\s*:'` over the diff → **0** (no bare `except:`, no
   `except: pass`). Every stay/unsupported/invalid path carries an explicit
   message (`:97-102`, `:123-131`, `:143`).
6. **Tests were written first and cover the failure cases listed in dnl.7
   (collision, precondition failed, crash at each step).** [x] PR #166's body
   pastes the RED run (collection error: `ModuleNotFoundError: No module
   named 'organize_music.ops.plan_art'`, `2 warnings, 1 error`). All six
   required cases are present in `test_plan_art.py`: folder fully emptied →
   art moves (`:95`); one audio left behind → art stays (`:120`); audio split
   3/1 → art goes with the 3 (`:137`); root art never moves (`:156`);
   identical art at destination → purge step (`:172`); different art →
   `cover-copy-1.jpg` (`:199`). Collision variants (`:239`, `:257`, `:323`,
   `:339`, `:357`, `:379`, `:396`, `:413`); precondition-failed analogue: a
   destination failing `validate_relative` → per-row `invalid` (`:462`).
   "Crash at each step" is N/A for a pure module (no fs call to crash
   around; the run-time net is the move op's, item 4). 29 tests → **29
   passed** (this run).
7. **Files are ≤ 200 lines, typed signatures, no dead code.** [x]
   `plan_art.py` = **200 lines** (the new-file cap is 200 — "the most lines a
   new file may have", `AGENTS_LOCAL.md` File limit block; under the 300
   `cap` that `scripts/check_repo_rules.py:74-75` enforces); the test file's
   580 lines are outside the `src/**/*.py` limit. Every signature annotated:
   `plan_art.py:48`, `:54`, `:65`, `:92`, `:97`, `:113`, `:117`, `:150`,
   `:169`. No dead code: all ten imports are used (checked against their
   call sites); every private helper is called; `_MOVING` (`:44`) at
   `:72`/`:192`, `_PURGE` (`:45`) at `:152`.

## Probes (this run, `/tmp/probe_dnl8.py`)

Edge cases the test suite does not cover (script and output below; run with
`.venv/bin/python /tmp/probe_dnl8.py`):

- **P1 case-only cross-folder rename of the folder's only audio** (override
  or template turns `Old/Album/1.mp3` into `old/album/1.mp3` — the same
  folder on exFAT; `identical` modelled as the route's contract, "whether the
  art at a destination is byte-identical to the row's file",
  `plan_art.py:9-10`; on a case-insensitive FS a destination whose key
  equals the row's key resolves to the same bytes): the art unit comes back
  `status=ok`, `proposed='Old/Album/cover.jpg'`, one move step
  `dst_root='purge'` — **the album's art is sent to the purge folder although
  no audio left the folder** (the move op's no-replace net cannot fire here:
  the destination resolves under `purge_dir`, not the library).
- **P1b** same scenario, with an `identical` that excludes the row's own key:
  the art is planned as a **needless case-only move** to
  `old/album/cover.jpg` (`via='Old/Album/.om-10.tmp'`) — the art "follows"
  an album that never left. Either route implementation misbehaves; the
  planner is the wrong layer to produce either outcome (F-1).
- **P2 purged unit in the claim set**: art A (id 3) → `Shared/cover.jpg`
  (byte-identical to file 7's art, which is in the batch and moves out, so
  the key is vacated); art B (id 5) → the same destination (different
  bytes); file 7 (id 7) → `Else/cover.jpg`. Result: **A purged (its suffix
  discarded, `_finalize` `:151`), B `renamed_copy` →
  `Shared/cover-copy-1.jpg`** — although the plain name is free, because the
  purged A (lowest `file_id`) won the C5 keeper slot (`copy_suffix.py:85-93`).
  If A were not in the claim set, B would keep the plain name (F-2).

## Quality gate

This run (repo at `origin/main` `658d611` + this review's doc): `ruff check .`
→ All checks passed; `ruff format --check .` → 239 files already formatted;
`pytest -q` → **1137 passed, 1 skipped, 5 warnings** (matches PR #166's
reported gate apart from commits merged since). `tests/ops/test_plan_art.py`
→ **29 passed**; `tests/test_no_unsafe_calls.py` → **3 passed**. Per-file
branch coverage (`coverage run --branch` over the planner's tests):
`plan_art.py` **100 stmts, 34 branches, 0 partial → 100%** (dnl.7's
acceptance criterion).

## Findings

**F-1 (P2, safety) — case-only cross-folder rename miscounted as the folder
emptying; filed as `organize_music-5wj`; blocks dnl.10.**
`_flows` (`plan_art.py:70-88`) compares folders by exact string: a case-only
rename across a folder boundary counts as the audio *leaving* F (and arriving
in a "different" folder). On the deployment filesystem (exFAT, case-
insensitive; `path_key` is the exFAT collision key, `paths.py:28-30`)
`Old/Album` and `old/album` are the same folder, so no audio left F, and PLAN
§6.8 (`WEB_UI_PLAN.md:470-472`, owner decision Q-7: "art never strands an
album still using it") says the art must stay. The module is internally
inconsistent: its vacated-keys logic uses case-insensitive key semantics
(`plan_art.py:191-194`, `is_case_only`; documented at `:20-21` "a case-only
rename vacates nothing"), while `_flows` uses case-sensitive equality.
Reachable via hand-typed overrides (`plan_pattern.py:132-134`) or a template
rendered from mixed-case tag values. PR #166 design decision 4 chose the
exact-match semantics and argued "any residual collision is caught at run
time by the move op's no-replace net"; that net only protects
`dst_root='library'` steps — for the purge step (which decision 2 itself
produces when `identical` matches, and which dnl.10 extends) the destination
resolves under `purge_dir` and the net cannot fire (probe P1: the art unit is
`dst_root='purge'`). Classification: wrong behaviour (P2) violating an
owner-decided plan invariant → **safety finding, blocks the next phase
(dnl.10)**.

**F-2 (P3, non-blocking) — purged units join the C5 claim set; filed as
`organize_music-zqg`.** The claim list includes every `_Pending`,
purged or not (`plan_art.py:198`), but `_finalize` discards a purged unit's
suffix result (`:151-161` uses `current → current` under the purge root,
ignoring `final`). A purged unit can therefore win the C5 keeper slot
(lowest `file_id`, key free — `copy_suffix.py:85-93`) and force a sibling
claiming the same vacated destination to be unnecessarily renamed
`-copy-1` (probe P2). Cosmetic (no data loss; the sibling art still lands
beside the audio); fix is one-line plus a regression test.

**F-3 (P3) — the preview contract under-states the purge step; filed as
`organize_music-5m4`; blocks dnl.14.** The 6u5 fix (`c9a41e3`)
states in `PlanStep` (`plan_types.py:26-34`) that "the preview carries these
three keys only … the route recomputes the full params from the real op id
when it persists the unit (as the rename tracer does in `web/drafts.py`)" —
and `web/drafts.py:151` does exactly that (recompute
`plan_move_params(src, dst, id)`, `dst_root` always `'library'`). The art
planner's purge step embeds the full 5-key `params_json` with
`dst_root: 'purge'` (`plan_art.py:150-161`) — the **only** encoding of the
purge intent (`proposed` echoes `current`). A route that follows the
documented recompute pattern would persist a library move with `src == dst`
that always fails at run time (`COLLISION`, `move.py:86-89` — the file
itself is at the destination) while the preview shows `ok` with "the
original goes to the purge folder"; the §6.8 identical-art rule would be
silently never executed. Same gap for `PlannedUnit.proposed`'s docstring
(`plan_types.py:46-59`), which does not cover a purged `ok` unit whose
`proposed` echoes the original path (`plan_art.py:28-30`). Docs-only fix;
the route bead (dnl.14) implements the persistence and must see the
contract.

## Considered and not filed

- **Run-time ordering of vacate-dependent claims** (probe P2: B claims the
  plain `Shared/cover.jpg` while file 7's unit leaves it — the outcome
  depends on execution order): the same C5 vacate semantics `plan_pattern`
  produces for audio swaps; the suffixer's output is a pure function of the
  claim multiset (`copy_suffix.py:66-75`) and dnl.10 owns ordering/stop
  rules. Inherited, not a dnl.7 regression.
- **The 5-key step shape in pattern units**: `plan_pattern.py:143-144` also
  embeds the full `plan_move_params` result (understated by the old
  `PlanStep` docstring — that half of 6u5's fix is correct and matches the
  code); only the purge step's `dst_root` is load-bearing, covered by F-3.
- **`proposed` of a purged unit echoing `current`** (a consumer reading
  `proposed` as "the final location" would be misled): intentional and
  documented (`plan_art.py:28-30`, PR #166 decision 2, asserted at
  `test_plan_art.py:186`); folded into F-3's docstring scope.
- **Duplicate `file_id` in `art_rows`** (degenerate): same caller-invariant
  reasoning dnl.6 applied to `plan_pattern` (probe P6 there).
- **NFC-vs-case folder variants**: `path_key` is NFC-normalised
  (`paths.py:28-30`); a folder differing from its variant only by NFC
  normalization hits F-1's grouping gap as well — covered by the same fix
  (group on `path_key`).
