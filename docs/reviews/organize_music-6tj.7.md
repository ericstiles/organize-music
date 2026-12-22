# Review: Reconcile diff (pure) (organize_music-6tj.7)

Paired review of `organize_music-6tj.6` (PR #103, merged as commit `4283b56`,
`feat(organize_music-6tj.6): add pure reconcile diff of disk walk vs files rows`),
which added `src/organize_music/scan/reconcile.py` (`DiskEntry`, `Action`,
`classify_kind`, `diff`) and `tests/scan/test_reconcile.py` (24 tests), and made
`db/files_repo.py`'s `FileRow` project `audio_hash` so same-size
`moved_externally` candidates can be disambiguated by stored audio hash.
Catalogue id P2-5-R.

Reviewer: Hermes run `local-1fb2ecd6bccb5f322bb1c7525ffc10939b8b6105b256de37bef3b476fbaf8582`
(**model qwen3.8-27**, not the `model:opus-5.5` the issue is labelled for; see
*Discrepancy* below).

## Verdict

**Approve.** No safety findings: the module is pure (no DB writes, no I/O) and
the guard tests plus a hand search of the diff confirm no code path can replace
or delete a library file. Two non-safety findings, filed as new issues:

- **`organize_music-thv`** (P2 bug, `discovered-from: organize_music-6tj.7`):
  the single-candidate `moved_externally` branch matches by size only, so an
  `art` entry can be attributed to a vanished `audio` row (and vice versa). An
  externally moved file keeps its name, hence its extension/kind, so a kind
  equality belongs in the `by_size` filter. `organize_music-6tj.8` (the scan
  job, `mutation-path`) applies these actions to the `files` table and is now
  `blocked-by` the fix.
- **`organize_music-fvk`** (P3 task, `discovered-from: organize_music-6tj.7`):
  duplicate `path_key`s in the `disk` input (degenerate; a real walk cannot
  yield them) make one row take two actions, violating the docstring's
  unconditional "no row … ever takes more than one action" invariant.

Nothing blocks the next phase (no safety findings); only 6tj.8 is sequenced
behind the P2 fix, and that fix is a one-line filter plus tests.

## Checklist (every item ticked, with evidence)

- **Plan §7 read, code compared line by line.** PLAN §7 (drift) rules map onto
  `diff` exactly: match by `path_key` (`reconcile.py:89-95,101`); present row,
  same size+mtime → `unchanged` (`:106-107`); present row differing → `changed`
  (`:108-109`); `missing`-status row reappearing, same size → `returned`,
  different size → `changed` (`:104-105`); a present/changed row whose key is
  absent on disk → `missing` (`:144-148`); unmatched entry matching exactly one
  missing-or-vanishing candidate by size → `moved_externally` (`:125-128`),
  with >1 candidates the injected audio hash must single out exactly one
  (`:129-136`), else `discovered` (`:137-140`). The signatures match the
  6tj.6 spec verbatim: `DiskEntry` (`:29-36`), `Action` (`:39-49`),
  `classify_kind(ext) -> str | None` (`:52-63`), `diff(disk, rows,
  hashes_for=None) -> list[Action]` (`:73-77`). `ART_EXTS`
  (`:26`) equals the PLAN §5 set (schema comment `0001_initial.sql:207`:
  "art: jpg jpeg png gif bmp webp"); audio comes from
  `metadata.AUDIO_EXTS` (`metadata.py:18`). `path_key` is NFC + casefold
  (`paths.py:24-26`), so a case-only rename is the same key. The one extra
  file beyond the two named, `files_repo.py`, is required by the spec's own
  hash rule (the old `FileRow` had no `audio_hash`); the field is appended in
  `_SELECT` order and every `FileRow` construction in the repo is by keyword
  (`files_repo.py:143`, `tests/scan/test_reconcile.py:44`), so nothing breaks.
- **Crash-matrix test (FaultyFs before/after each fs call) + recovery +
  assert_consistent, where the module performs disk changes.** N/A for this
  module: it performs no disk changes at all — no I/O and no DB writes
  (spec: "No DB writes, no I/O (hashes_for is injected)"). `diff` takes its
  data as arguments; the only imports are `FileRow` (a dataclass),
  `AUDIO_EXTS` (a frozenset) and `path_key` (a pure string function). The
  FaultyFs crash matrix belongs to modules that mutate disk state (the
  mutation engine, `tests/ops/test_recover_crash.py`); a pure function has no
  crash states to test.
- **No code path can replace or delete a library file.** Verified two ways.
  1. *The guard test.* `.venv/bin/pytest -q tests/test_no_unsafe_calls.py` →
     `3 passed` (it greps every `*.py` under `src/organize_music` except
     `fsops/` for `os.rename`/`os.replace`/`os.remove`/`os.unlink`/
     `shutil.move`/`shutil.rmtree`/`Path.rename`/`Path.replace`/`Path.unlink`).
  2. *A hand search of the PR #103 diff* (518 lines): zero filesystem call
     tokens in any added line (a `grep -E 'os\.|shutil|\.rename\(|\.replace\(|
     \.unlink\(|\.remove\(|rmtree|open\('` over the added lines returns
     nothing); the only rename/move-family tokens are docstring words
     ("case-only rename", "moved_externally"), a test-local variable named
     `moved`, and the commit message.
- **Preconditions (path, size, mtime_ns, row_version) checked before the first
  disk change.** N/A: the module makes no disk changes; `diff` is a pure
  function of its arguments. Preconditions of the *applied* actions
  (`PRECONDITION_FAILED`, PLAN §8) belong to the scan job / mutation units that
  consume these actions (Phase 2 6tj.8 and later).
- **Errors are explicit and use the documented codes; no bare except, no
  `except: pass`, nothing swallowed.** `grep -c except
  src/organize_music/scan/reconcile.py` → `0`: the module has no `except`
  clause at all (a pure data comparison), and the `files_repo.py` change adds
  none. Nothing can be swallowed where nothing can fail.
- **Tests written first, covering the failure cases listed in 6tj.6.** All
  four tests 6tj.6 lists to write first are present in
  `tests/scan/test_reconcile.py`: one table test per rule (`:95-246`), two
  same-size candidates without hashes → `discovered` (no guessing, `:167`),
  case-only path difference counts as the same key (`:254`), output
  deterministic in order (`:267`). Invariants beyond the list: at most one
  action per row/entry (`:286`), gone rows ignored (`:298`, and the schema
  enforces `CHECK ((path IS NULL) = (path_key IS NULL))` at
  `0001_initial.sql:26-27`, so a gone row can never be a candidate), empty
  inputs (`:305`). 24 tests, all passing. TDD evidence: the PR is a single
  commit (`4283b56`) so history cannot prove order; the 6tj.6 notes record the
  tests were written in the original run and that the RED state was
  reproduced ("RED reproduced at base 5b4afcd (ModuleNotFoundError on
  collect)").
- **Files <= 200 lines, typed signatures, no dead code.** `wc -l`:
  `reconcile.py` 150 (<= 200 ✓). Every `def` is typed: `classify_kind(ext:
  str) -> str | None`, `_sort_key(action: Action) -> tuple[int, int, str,
  str]`, `diff(disk: Sequence[DiskEntry], rows: Sequence[FileRow],
  hashes_for: Callable[[DiskEntry], str | None] | None = None) ->
  list[Action]`, both dataclasses fully annotated. No dead code: every
  module-level name is used in code or tests; `ruff` (unused-import check)
  is green. `tests/scan/test_reconcile.py` is 309 lines: above the template's
  200 but **not a repo-rule violation** — the enforced limit
  (`tests/test_file_length.py:8`) and `hermes-file-limit` (AGENTS_LOCAL.md
  "File limit") glob `src/**/*.py` only. See *Considered and not filed*.

## Quality gate

`ruff check . && ruff format --check . && pytest -q` on
`bd/organize_music-6tj.7` (branch created from `origin/main` `7f72074`, which
includes merged PR #103), run under the project venv:

```
ruff check .          -> All checks passed!
ruff format --check . -> 158 files already formatted
pytest -q            -> 625 passed, 1 skipped, 5 warnings in 7.29s
```

The 1 skip is `tests/fsops/test_primitives.py:80` (case-sensitive-filesystem
test, meant for the Pi's exFAT and APFS), the same known skip the 6tj.5
review recorded; the 5 warnings are third-party deprecations
(starlette/fastapi/httpx, yoyo-migrations).

`organize_music-6tj.6`'s own acceptance criterion — 100% branch coverage on
`reconcile.py` — re-verified:
`pytest --cov=organize_music.scan.reconcile --cov-branch
tests/scan/test_reconcile.py` → `reconcile.py 69 stmts, 34 branches, 0
missing, 100%` (24 passed).

## Findings

- **`organize_music-thv`** (filed, P2 bug, `discovered-from:
  organize_music-6tj.7`; `organize_music-6tj.8` now `blocked-by` it):
  `reconcile.py:125` filters candidates by size only. An `art` disk entry of
  size 100 against a single vanished `audio` row of size 100 returns
  `Action("moved_externally", row.file_id, entry)` (probed both directions);
  the scan job would then re-point an audio row at a `.jpg` (or an art row at
  a `.mp3`) and the new file never gets a `discovered` row — and the
  misattribution is sticky (next scan pairs by key and reports `unchanged`).
  A real external move preserves the file name, so `kind` equality is a sound
  fix. The multi-candidate hash branch is already kind-safe (art rows store no
  audio hash to match). PLAN §7 is silent on kind — this is a spec gap the
  literal implementation inherited. Non-safety (DB rows only; no disk
  mutation), but it corrupts drift state, so the mutation-path consumer
  (6tj.8) is sequenced behind the fix.
- **`organize_music-fvk`** (filed, P3 task, `discovered-from:
  organize_music-6tj.7`): `diff([E("a/b.mp3", 100, t1), E("a/b.mp3", 100,
  t2)], [R(1, "a/b.mp3")])` returns two `changed` actions for row 1 — pass 1
  pairs every entry, so duplicate `path_key`s violate the docstring's
  unconditional invariant (`reconcile.py:12-13`). Unreachable from the only
  producer (a single walk cannot emit the same relative path twice), so this
  is defense of a documented contract: collapse first-wins by `path_key` or
  validate.

Considered and not filed (no behavior to fix in this phase):

- `test_reconcile.py` at 309 lines is above the review template's 200 and the
  300 hard cap, but both enforced limits glob `src/**/*.py` only
  (`tests/test_file_length.py:8`; AGENTS_LOCAL.md "File limit"). The module
  it tests is 150 lines. If the owner wants the limit to apply to tests, that
  is a policy change to `test_file_length.py`'s glob, not a defect here.
- Greedy tie-break when several unmatched entries compete for one candidate
  row is path-order-dependent (`reconcile.py:117-120` sorts `unmatched` by
  path). Deterministic and pinned by
  `test_output_deterministic_regardless_of_input_order`; the plan prescribes
  no preference, so which entry "wins" the last slot is an acceptable
  deterministic choice.
- `classify_kind` is case-sensitive by contract ("lower-case extension"); the
  only producer lower-cases (`scanner.py:32,50`), so the contract is met.
  Case-folding inside `classify_kind` would be belt-and-braces, not a fix.
- The `changed` handling of a reappearing `missing` row of a *different* size
  (`reconcile.py:104-105`) is the docstring's documented choice; PLAN §7
  specifies only the same-size case (`returned`). Applying `changed`
  (re-read tags, re-hash) is the correct treatment for a file that changed
  while it was missing.

## Discrepancy (operational, noted not blocking)

The issue and its `model:opus-5.5` label expect this review by a stronger
model than the one that actually performed it (this run is **qwen3.8-27**).
The review is mechanical — a line-by-line code/plan comparison, hand probes
of the edge semantics, a hand search of the diff, the guard tests, and the
quality gate — so the model choice does not change the technical verdict. The
owner may decide whether to have this paired review re-run by the labelled
model; it does not block the phase.
