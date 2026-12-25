# Review: Audio hash: m4a mdat ranges (8su.3)

Paired review of `organize_music-8su.3` (the m4a audio-payload range, plan C3,
P3-2: `src/organize_music/audiohash/mp4_ranges.py` plus
`tests/audiohash/test_mp4_ranges.py`; PR #141, feature commit `b4b511c`, merged
2026-12-25). The review target is the code as it is on `origin/main`
`ab1222c` after 8su.3 landed (the diff `b4b511c` adds two new files and updates
one — `mp4_ranges.py` +77, `test_mp4_ranges.py` +134,
`audiohash/__init__.py` +5/−1, 215 insertions total, all read line by line).
Catalogue id P3-2-R.

Reviewer: this Hermes run (model Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed).
The issue carries the label `model:opus-5.5`; this run used Qwen3.8-27B, so the
verdict is offered for the human reviewer to confirm under the intended model,
not as a binding Opus sign-off (flagged below as finding F-1, not a code
finding). Same situation as the b8p.25, b8p.27 and 8su.2 reviews.

## Verdict

**Approve.** No safety findings, nothing blocks the next phase (8su.5 "Audio
hasher" and 8su.10 "End-of-phase review: Phase 3"). The module matches the
contract quoted in 8su.3 and plan C3 exactly — the one interpretive choice
(plan's "bytes of the mdat atoms" read as the atom's data, not its 8/16-byte
box header) is the issue spec's own wording, is stable under tag rewrites
(probe below), and is documented in the code; the module performs no file I/O,
so the no-replace/no-delete invariant, the crash matrix and the precondition
ordering all resolve to "no disk change in this module" (evidence in the
checklist). Its errors are five explicit `HashRangeError` raises with
descriptive messages; nothing is caught or swallowed (zero `except` clauses).
One process finding (model label, F-1); four considered-and-not-filed notes.

## What the module does (and how it maps to the plan and the contract)

`mdat_ranges(read_at, size)` (`mp4_ranges.py:30`) is pure: it takes a
`read_at(start, count)` reader plus the file's total size, and walks the
top-level ISO base media boxes from offset 0, returning the `(start, end)`
range of each `mdat` box's data in file order.

- **Header** (`:48-53`): each box is a 4-byte big-endian size followed by a
  4-byte type; a truncated header (fewer than 8 bytes left) raises
  (`:49-50`).
- **Size field 1** (`:54-58`): an 8-byte 64-bit `largesize` follows the header
  (16-byte header); a truncated largesize raises (`:55-56`).
- **Size field 0** (`:59-61`): the box runs to the end of the file
  (`atom_size = size - off`).
- **Any other size** (`:62-64`): the 32-bit value is the box size.
- **Sanity** (`:65-71`): a box whose size is below its own header raises
  (`:65-68`); a box overrunning the file end raises (`:69-71`). Because the
  below-header check forces `atom_size >= header_len >= 8`, `off = atom_end`
  (`:74`) strictly increases and the walk always terminates.
- **Collection** (`:72-73`): each `mdat` contributes `(off + header_len,
  atom_end)`; no `mdat` at all raises (`:75-76`).

Line-by-line against the contract quoted in 8su.3 ("What to do") and plan C3
(`WEB_UI_PLAN.md:88-96`; catalogue row P3-2, `WEB_UI_ISSUES.md`):

| Contract element | Code | Match |
|---|---|---|
| `def mdat_ranges(read_at: Callable[[int, int], bytes], size: int) -> list[tuple[int, int]]` | `mp4_ranges.py:30` — exact signature | ✓ |
| "walk top-level atoms: 4-byte big-endian size + 4-byte type" | `:48-53` | ✓ |
| "size==1 -> 64-bit largesize follows" | `:54-58` (guard `:55-56`, 8-byte 64-bit read `:57`, `header_len = 16` `:58`) | ✓ |
| "size==0 -> to end of file" | `:59-61` | ✓ |
| "collect (payload_start, payload_end) for type b'mdat'" | `:72-73` | ✓ |
| "error (HashRangeError) on size < header" | `:65-68` | ✓ |
| "overrun past file size" | `:69-71` | ✓ |
| "no mdat" | `:75-76` | ✓ |
| "No nested atom parsing" (out of scope) | single flat walk; the box data is never inspected, recursion impossible | ✓ |
| Plan C3: "for m4a, hash the bytes of the top-level `mdat` atoms in file order" | file-order walk, one range per `mdat`; the hash that consumes the ranges arrives in P3-3 (8su.5) | ✓ (interpretation note below) |
| "No file I/O here" | no `open`/`os.`/`pathlib`/`shutil` reference in `mp4_ranges.py` (grep: no match) | ✓ |

No drift found. Two interpretation notes, recorded for the reviewer, neither
a deviation from the contract's intent:

- **"Bytes of the mdat atoms" = the atom's data, not its header.** Plan C3's
  wording ("hash the bytes of the top-level mdat atoms") could be read to
  include the 8/16-byte box header; the issue's own spec says "collect
  (payload_start, payload_end)", which is what the code does (`:72-73`,
  payload starts just after the header). Both readings yield a tag-rewrite-
  stable hash — a retag rewrites `moov` and never touches `mdat`, so the
  header bytes are constant across edits — and the payload-only reading
  matches plan C3's "BLAKE2b-128 over the audio payload only" and the mp3
  counterpart (`payload_range` returns audio bytes only). Probe below confirms
  the stability property directly.
- **Error set is one beyond the contract, in the safe direction.** The
  contract names three error causes (size < header, overrun, no mdat); the
  code also raises on a truncated header or largesize (`:49-50`, `:55-56`).
  These are a stricter superset — the contract's "overrun past file size"
  covers the same conditions imprecisely — with a more precise message for
  each, so no file that would pass the contract's errors gains a range.

## Checklist (every item answered, with evidence)

- **Read the plan sections quoted in 8su.3 and compare the code line by
  line.** Plan C3 (`WEB_UI_PLAN.md:88-96`) and the catalogue row were read;
  the mapping table above covers the full contract against
  `mp4_ranges.py` with line references, and the whole `b4b511c` diff (3
  files, 215 insertions) was read line by line. The two interpretation notes
  above are documented, not drift.

- **Every state transition has a crash-matrix test (FaultyFs before/after
  each fs call) followed by recovery and assert_consistent, where the module
  performs disk changes.** N/A: the module performs **no filesystem calls
  and has no state** — `mp4_ranges.py` contains no `open`/`os`/`pathlib`/
  `shutil`/`rename`/`unlink` reference (grep: no match) and no module-level
  mutable state; the docstring says so (`:9-11`). There is no disk change in
  this module to matrix; the fs side (the `read_at` reader, range-hashing)
  belongs to the P3-3 hasher (`organize_music-8su.5`), which will carry the
  matrix.

- **No code path can replace or delete a library file.**
  `pytest -q tests/test_no_unsafe_calls.py` → **3 passed** (this run). A hand
  search of the full `b4b511c` diff (case-insensitive
  `rename|replace|unlink|rmtree|shutil|os.remove|move`) returned **0
  matches**; the diff adds exactly two files and updates the package
  `__init__.py` (docstring + export). The only error paths are raised
  `HashRangeError`s, which touch no filesystem at all.

- **Preconditions (path, size, mtime_ns, row_version) are checked before the
  first disk change.** N/A: the module makes no disk change and no DB access;
  it validates only internal preconditions (truncated header, size below
  header, overrun, no mdat) on caller-supplied bytes plus the declared size.
  File-level preconditions (path, size, `mtime_ns`, `row_version`) are the
  P3-3 hasher's (`organize_music-8su.5`) to check before it reads a file.

- **Errors are explicit and use the documented codes; no bare `except`, no
  `except: pass`, nothing swallowed.** `mp4_ranges.py` has **zero** `try`/
  `except` clauses (grep: no match). It raises exactly one exception type,
  `HashRangeError` (imported at `:18`, defined in `mp3_range.py:39-40`), from
  five sites, each with a message naming the box type, offset and/or size
  (`:50`, `:56`, `:66-68`, `:71`, `:76`). The plan's API-level error codes
  (`WEB_UI_PLAN.md:537-548`) live in `errors.py` at the API layer; a pure
  module raising a typed range error that the P3-3 hasher maps is the
  pattern plan §"Pure modules" prescribes. Nothing is caught or swallowed.

- **Tests were written first and cover the failure cases listed in 8su.3
  (collision, precondition failed, crash at each step).** PR #141's body
  pastes the RED run: the test module failed collection with
  `ImportError: cannot import name 'mdat_ranges'` before the implementation
  existed. All seven cases 8su.3 listed to write first are present in
  `tests/audiohash/test_mp4_ranges.py`: ftyp+moov+mdat (`:47`), mdat before
  moov (`:57`), two mdat atoms (`:63`), 64-bit size (`:73`), size-0 last
  atom (`:79`), corrupt size → `HashRangeError` (`:109`), and the real
  `tests/fixtures/silence.m4a` yielding at least one range (`:85`) — plus
  `test_no_mdat_raises` (`:98`), `test_empty_file_raises` (`:104`),
  `test_atom_overrunning_file_end_raises` (`:116`),
  `test_truncated_header_raises` (`:123`) and
  `test_truncated_largesize_raises` (`:130`). The checklist's generic
  "collision, precondition failed, crash at each step" maps to the
  corrupt/overlapping box-size cases (collision: `:109`, `:116`), the
  truncated-read cases (precondition: `:123`, `:130`), and "crash at each
  step" is N/A (pure function, no disk step to crash). This run independently
  re-verified the 8su.3 acceptance criterion: branch coverage on
  `mp4_ranges.py` is **100% (37 stmts, 18 branches, 0 missing)** — exactly
  the PR's claim.

- **Files are <= 200 lines, typed signatures, no dead code.** `wc -l` at
  `b4b511c`: `mp4_ranges.py` **77** (new file, under the 200 limit),
  `audiohash/__init__.py` 12 → **16** (+4 on an existing file, far under the
  +15-line ratchet; this review's own diff touches no `src/` file, so the
  file-limit check is unaffected). The only function is fully typed
  (`mp4_ranges.py:30`). No dead code: all three module constants are used
  (`_BOX_HEADER` `:23` at `:49,:50,:58,:61`; `_LARGE_HEADER` `:25` at
  `:55,:58`; `_MDAT` `:27` at `:72`) and `__all__` (`:20`) matches the public
  name. The test file is 134 lines; all 12 tests run (this run: 12 passed).

## Probes (this run, `/tmp/review_8su4_probe.py`)

```.venv/bin/python /tmp/review_8su4_probe.py` → 8 passed, 0 failed:

PASS  tag rewrite (moov) leaves the mdat-payload hash unchanged  [moov 108->258 bytes; hashes 0c0e3aae...]
PASS  different mdat bytes change the hash  [8a138f1a... vs 0c0e3aae...]
PASS  largesize==0 fails closed (ISO says to-EOF)  [box b'mdat' at offset 0 sizes 0, below its header]
PASS  mid-file short read fails closed (HashRangeError)  [no mdat atom in 140-byte file]
PASS  5 GiB mdat via 64-bit largesize  [[(16, 5368709136)]]
PASS  mid-file size-0 swallows the mdat (fail closed)  [no mdat atom in 124-byte file]
PASS  fixture top-level boxes (independent walk)  [[('ftyp', 0, 28), ('free', 28, 8), ('mdat', 36, 115), ('moov', 151, 854)]]
PASS  fixture mdat range matches test expectation  [[(44, 151)]]
```

- **P1/P2** hash the mdat-payload ranges with BLAKE2b-128: a retag that
  rewrites `moov` (108 → 258 bytes) leaves the hash unchanged, while
  different mdat bytes change it — plan C3's stability property holds.
- **P3** a 64-bit `largesize` of 0 raises (fail closed) — see *Considered*.
- **P4** a reader returning fewer bytes than the declared size allows fails
  closed with `HashRangeError` (diagnostic can be imprecise — see
  *Considered*).
- **P5** a 5 GiB mdat (64-bit largesize, no allocation) yields
  `[(16, 5368709136)]` — the 64-bit path is correct at scale.
- **P6** a mid-file size-0 `free` box swallows the `mdat` bytes per ISO's
  to-EOF rule, so the walker fails closed ("no mdat atom") rather than
  returning a range that hides a malformed layout.
- **P7** an independent walk of the real fixture finds four top-level boxes
  — `ftyp` (0, 28), `free` (28, 8), `mdat` (36, 115), `moov` (151, 854); the
  test's expected `[(44, 151)]` is byte-exact (mdat data starts at 36+8=44),
  and the `free` box is skipped, not hashed.

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . &&
.venv/bin/pytest -q` on `bd/organize_music-8su.4` (from `origin/main`
`ab1222c`), run under the project venv (Python 3.13.5, ruff 0.17.7):

```
ruff check .          -> All checks passed!
ruff format --check . -> 204 files already formatted
pytest -q             -> 860 passed, 1 skipped, 5 warnings in 16.10s
```

The 1 skip is the case-sensitive-filesystem skip in
`tests/fsops/test_primitives.py` (runs on exFAT/APFS) — pre-existing and
unrelated. The 5 warnings are third-party deprecations — pre-existing and
unrelated (same as the 8su.2 review recorded). No `src/` file is touched by
this review, so the file-limit check is unaffected; branch coverage on
`mp4_ranges.py` is 100% (37 stmts, 18 branches, 0 missing), re-verified this
run.

## Findings

**F-1 (process, not a code finding).** The issue is labelled
`model:opus-5.5`; this run is Qwen3.8-27B. The verdict is offered for the
human reviewer to confirm under the intended model. Same as the b8p.25 review
(its F-3), the b8p.27 review (its F-2) and the 8su.2 review (its F-2).

## Considered and not filed

- **64-bit `largesize` of 0.** ISO/IEC 14496-12 §12.2.1 says a box whose
  64-bit largesize is zero runs to the end of the file; the code raises
  (`"sizes 0, below its header"`, `:65-68`) — probe P3 confirms fail closed.
  This matches the 8su.3 contract verbatim ("error … on size < header"), and
  the case requires a >4 GB box (a 32-bit size field of 1 exists precisely to
  describe a box too big for 32 bits) whose authoring tool emits a zero 64-bit
  size: a defect that does not occur in a music library. Not a defect.
- **Short reads from `read_at`.** The docstring says the reader "returns up
  to count bytes"; a reader that returns fewer bytes than the declared size
  allows (e.g. the file shrank between a size probe and the read) misdecodes
  box types and the walk fails closed — probe P4 shows a `HashRangeError`,
  but the message can be imprecise ("no mdat atom in 140-byte file" instead
  of a short-read diagnostic). A `len(header) != _BOX_HEADER` guard would
  sharpen it; the in-practice window is effectively zero (per plan C4 the
  only writer holds the process-wide writer lock, and P3-3 checks size/mtime
  preconditions before reading), and fail-closed holds either way. Cosmetic
  diagnostic, not worth a bead.
- **`audiohash/__init__.py` is not in 8su.3's "Files" list.** The export the
  commit adds (`:10,:14`) is required for the package public API — the tests
  import `from organize_music.audiohash import mdat_ranges`, and
  `__all__` is the API — and the PR body documents it. Same pattern as
  8su.1 (`fded216` added the package with its `__init__` exports).
- **`HashRangeError` lives in `mp3_range.py`, not a shared errors module.**
  The PR body names this as the design: "the one shared error type for range
  failures", re-exported via `audiohash/__init__.py` so the import path is
  stable for P3-3. Moving it would be a public-API change this review is
  forbidden from making; a `shared errors` extraction could be filed as P3
  polish if the owner wants it.
