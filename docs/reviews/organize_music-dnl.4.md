# Review: Collision suffixer (dnl.3)

Paired review of `organize_music-dnl.3` (the collision suffixer, plan C5, P4-2a:
`src/organize_music/ops/copy_suffix.py` plus `tests/ops/test_copy_suffix.py`;
PR #157, commit `be64d38`, merged 2026-12-26). The review target is the code as it
is on `origin/main` after dnl.3 landed (the diff `9946927..be64d38`: 2 files,
350 insertions / 0 deletions — `copy_suffix.py` +101, `test_copy_suffix.py` +249 —
all read line by line). At review time `origin/main` is `b474a97` (dnl.3 plus one
unrelated `hpg.1` commit); the dnl.3 change is unchanged from its merge. Catalogue
id P4-2a-R.

## Verdict

**APPROVE.** No safety findings: the module is pure (returns strings; no
filesystem or DB access) and no code path can replace or delete a library file
(checklist item 3 below). One P2 functional finding, **F-1** (the keeper branch
ignores keys already assigned in the batch → a duplicate final key is possible
and the result depends on claim order, against the documented determinism and
plan C5 "free in the batch"), filed as `organize_music-rc8`; it blocks
`organize_music-dnl.5` (the next consumer of the suffixer). Data loss is excluded
by the plan C5 runtime net (WEB_UI_PLAN.md:128-130: a unit whose name is taken
when the move runs fails with `PRECONDITION_FAILED`; "Retry failed" re-previews
with a new N), so F-1 is classified functional, not safety. Nothing else blocks
the next phase.

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Qwen3.8-27B (same mismatch as 8su.6 recorded).

## What the module does (and how it maps to the plan and the contract)

Sources compared line by line:

- Plan C5: `docs/WEB_UI_PLAN.md:113-133` — decision Q-1 (never overwrite, never
  need a human mid-batch); "Taken" = exists on disk, in the DB, or as another
  file's target in the same batch, case-insensitive after NFC (:116-117); keeper
  rules 1-3 (:118-121); `-copy-N` before the extension, N the lowest free
  "on disk, in the DB, and in the batch" (:122-124); applies to identical audio
  too (:125-127); N fixed at preview time, `PRECONDITION_FAILED` at run time
  (:128-130).
- dnl.3 spec (the bead): `Claim` frozen dataclass, `with_copy(target, n)`,
  `assign_suffixes(claims: Sequence[Claim], taken_keys: Set[str]) ->
  dict[int, str]`; files `src/organize_music/ops/copy_suffix.py`,
  `tests/ops/test_copy_suffix.py`; "No disk access; taken_keys comes from the
  caller".
- Catalogue row P4-2a: `docs/WEB_UI_ISSUES.md:101`.

Mapping (plan/spec item → code → status):

| Contract item | Code | Status |
|---|---|---|
| `Claim` frozen dataclass: `file_id: int`, `target: str`, `bitrate_kbps: int \| None`, `already_there: bool` | `copy_suffix.py:20-33` | match, field-for-field |
| `with_copy` inserts `-copy-N` before the last component's extension (`a/01-T.mp3` → `a/01-T-copy-1.mp3`) | `copy_suffix.py:36-47` (`rpartition("/")` + `os.path.splitext`) | match (interpretation notes N-1, N-2) |
| Group claims by `paths.path_key(target)` (NFC, case-insensitive) | `copy_suffix.py:75-77`; `path_key` = NFC-normalise then casefold, `paths.py:23-25` | match |
| Keeper rule 1: a file already at the target | `_c5_sort_key` first component (`0 if already_there else 1`), `:57` | match |
| Keeper rule 2: among incoming, highest bitrate (`None` below any real value) | `br_key = inf if None else -br`, `:59` | match |
| Keeper rule 3: ties to lowest `file_id` | third sort component, `:60` | match |
| Keeper keeps target unless its key is in `taken_keys` and it is not `already_there` | `:84` (`keeper_keeps = keeper.already_there or key not in taken_keys`) | matches the spec letter; plan C5 "free in the batch" is **not** applied to the plain name — **F-1** |
| Others get the lowest N ≥ 1 free of `taken_keys` and of keys assigned in this call | `:91-100` (while-loop over `with_copy`, checked against `taken_keys` and `assigned`) | match |
| Deterministic regardless of the order of `claims` (docstring `:71-72`) | group iteration follows input order (`:75-81`); keeper branch never consults `assigned` | **broken — F-1** |
| Applies to identical audio too (C5 :125-127) | no special-casing in the module: every colliding claim is suffixed like any other | match |
| N fixed at preview, `PRECONDITION_FAILED` at run time (C5 :128-130) | N/A at module level: the executor's job; the module is pure by the dnl.3 spec | N/A |
| No disk access (dnl.3 "Out of scope") | imports `os` (used only for `os.path.splitext`, a string operation, `:45`), `collections.abc`, `dataclasses`, `organize_music.paths` (only `path_key`; the `lstat` walk in `resolve_target` is not imported) | match |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in dnl.3 and compare the code line by
   line.** [x] Plan C5 (`WEB_UI_PLAN.md:113-133`) mapped against
   `copy_suffix.py` in the table above; one gap found (the keeper's plain name
   is not checked for "free in the batch") → filed as F-1
   (`organize_music-rc8`).
2. **Every state transition has a crash-matrix test (FaultyFs before and after
   each fs call) followed by recovery and assert_consistent, where the module
   performs disk changes.** [x] N/A: the module performs no disk changes (pure).
   Evidence: diff `9946927..be64d38` adds exactly two files; `copy_suffix.py`
   contains no filesystem call (`os` is used only for `os.path.splitext`,
   `:45`); the test file is plain "data in, dict out" (its module docstring says
   so).
3. **No code path can replace or delete a library file.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand search of the
   full diff `9946927..be64d38` for `rename|replace|unlink|remove|rmtree|move`
   → **1 match**: the prose word "move" in the `Claim` docstring
   ("rather than being an incoming move", `copy_suffix.py:27`), not a call.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before the
   first disk change.** [x] N/A: no disk change in this module; the
   precondition check is the executor's job (plan C5 "When N is fixed",
   `WEB_UI_PLAN.md:128-130`).
5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] The module contains **no
   try/except at all** (grep of the diff for `except` → 1 match, prose in the
   `assign_suffixes` docstring, `copy_suffix.py:73`). Nothing to swallow: the N
   search loop terminates because `taken_keys` is finite and N grows unbounded.
6. **Tests were written first and cover the failure cases listed in dnl.3
   (collision, precondition failed, crash at each step).** [x] PR #157's body
   pastes the RED run (`ModuleNotFoundError: No module named
   'organize_music.ops.copy_suffix'`). All five "tests to write first" cases
   are present in `tests/ops/test_copy_suffix.py`: three incoming → highest
   bitrate keeps, others `-copy-1`/`-copy-2` (`:53`); an existing file at the
   target keeps it and all incoming get suffixes (`:68`); `-copy-1` already
   taken → `-copy-2` (`:84`); case-insensitive collision `A.mp3` vs `a.mp3`
   (`:98`); deterministic output (`:110`). "Precondition failed, crash at each
   step" is N/A for a pure module (no fs call to crash around). 24 tests,
   **24 passed** (this run).
7. **Files ≤ 200 lines, typed signatures, no dead code.** [x]
   `copy_suffix.py` = **101 lines**; every signature annotated
   (`:36`, `:50`, `:63`); no dead code (`Claim`, `with_copy`, `_c5_sort_key`,
   `assign_suffixes` are all used; `_c5_sort_key` by `:82`).

## Probes (this run, `/tmp/probe_dnl4.py`)

F-1 repro (run on `origin/main` b474a97): three claims, `taken_keys` empty —
two collide on `a/x.mp3`, the third (incoming, its target free on disk and in
the DB) wants `a/x-copy-1.mp3`, exactly the name the first collision-suffixed
file receives:

```
order (2,3,1): {2: 'a/x.mp3', 3: 'a/x-copy-1.mp3', 1: 'a/x-copy-1.mp3'}  duplicate-final-keys={'a/x-copy-1.mp3': 2}
order (1,2,3): {1: 'a/x-copy-1.mp3', 2: 'a/x.mp3', 3: 'a/x-copy-2.mp3'}     duplicate-final-keys={}
order (3,2,1): {2: 'a/x.mp3', 3: 'a/x-copy-1.mp3', 1: 'a/x-copy-1.mp3'}  duplicate-final-keys={'a/x-copy-1.mp3': 2}
all orders equal: False
```

Boundary check in the same probe: with the third claim `already_there=True`
(its key then arrives in `taken_keys` from the disk listing) → no duplicate in
either order, `there orders equal: True`. The duplicate therefore needs an
incoming keeper whose plain key is free on disk and in the DB.

Structural note: two claims' *suffixed* names can never collide across groups
(a suffix is inserted into distinct stems, so the results stay distinct), and
`assigned` (shared across groups, `:80`) would catch that anyway; the only
reachable duplicate is a *plain* target of one group equal to another group's
suffix family — the probe case. Realistic: C5 itself creates `-copy-N` names on
disk in earlier runs, and patterns or hand-typed targets can produce them.

## Quality gate

This run (repo at `origin/main` + this review's doc): `ruff check .` → All
checks passed; `ruff format --check .` → 228 files already formatted;
`pytest -q` → **1062 passed, 1 skipped, 5 warnings**. Per-file branch coverage
(`--cov=organize_music.ops.copy_suffix --cov-branch`): `copy_suffix.py`
**47 stmts, 0 miss, 10 branch, 0 partial → 100%** — matches PR #157's claim and
dnl.3's acceptance criterion. `tests/ops/test_copy_suffix.py` +
`tests/test_no_unsafe_calls.py` → **27 passed**. No `src/` file is touched by
this PR, so the file-limit check is unaffected.

## Findings

**F-1 (P2 functional) — filed as `organize_music-rc8`; blocks
`organize_music-dnl.5`.** The keeper-keeps branch
(`copy_suffix.py:84-88`) checks the plain key against `taken_keys` (disk + DB)
but never against `assigned` (keys handed out earlier in this call), and group
iteration follows input order (`:75-81`). When an earlier-processed group
suffixes a file onto a later group's plain target (probe: `a/x.mp3` →
`a/x-copy-1.mp3` = another claim's target), two claims end with the same
NFC-casefolded key, and the whole result depends on the order of `claims` —
contradicting the docstring's determinism promise (`:71-72`) and plan C5's
"N free ... in the batch" (`WEB_UI_PLAN.md:122-124`). Impact: a preview can
show two rows with the same `dst`; at run time the plan's
`PRECONDITION_FAILED` net (`:128-130`) fails the second unit and "Retry failed"
re-previews it with a new N — so no data loss, but a batch unit failure plus
order-dependent output. Classification: wrong behavior on the mutation path
(P2), not a data-loss safety finding; the fix is small (keeper condition must
also exclude `assigned`; iterate groups in sorted-key order), and the fix
blocks dnl.5, the next consumer of the suffixer.

## Considered and not filed

- **N-1:** `with_copy` on a leading-dot name (`.gitignore`) puts the suffix
  after the whole component, because `os.path.splitext` does not treat a
  leading dot as an extension separator. Matches the documented behavior and
  the test at `test_copy_suffix.py:45-47`; consistent with "before the
  extension".
- **N-2:** casefold (not lowercase) for the key is a strictly case-insensitive
  normalisation; plan C5 says "case-insensitive after NFC" — casefold is the
  correct strict reading. No change needed.
- **`os` import** in a "pure" module: used only for `os.path.splitext` (a string
  operation); no filesystem handle is opened anywhere. No change needed.
- **Two claims with the same `file_id` in different groups:** the dict result
  would last-wins one of them. Caller invariant (one claim per file); the
  function contract is per-file claims. Not a module bug.
- **Two `already_there` claims on one key:** degenerate input (two rows at the
  same path); the C5 keeper tie-break (bitrate → `file_id`) picks one and the
  other is suffixed — consistent with the plan.
- **N search loop termination:** `taken_keys` is finite, N grows unbounded →
  the loop always exits. No change needed.
