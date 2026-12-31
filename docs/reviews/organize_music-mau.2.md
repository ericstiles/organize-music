# Review: the tag writer (mau.1, tags/writer.py)

Paired review of `organize_music-mau.1` (P5-1: `src/organize_music/tags/` — the
only module allowed to write tag fields; PR #202, squashed commit `f954b84`,
merged 2026-12-31). The review target is the code as it is on `origin/main` at
review time (`f954b84`, the tip). The diff `3eab59c..f954b84` adds exactly five
new files (323 insertions / 0 deletions: `tags/__init__.py` +17, `tags/writer.py`
+95, `tests/tags/__init__.py` +1, `tests/tags/test_writer.py` +149,
`tests/test_import_boundaries.py` +61) and touches no existing file — all read
line by line. Catalogue id P5-1-R.

## Verdict

**APPROVE WITH FINDINGS.** The module matches the mau.1 spec and plan C7 line
by line, is the single contained writer (import-boundary test enforces
`mediafile` → `tags/writer.py` only, `mutagen` → `tag_reader.py` +
`tags/writer.py` only), cannot replace or delete a file (its save is an
in-place byte rewrite — inode preserved, verified empirically), refuses a
rejected write before opening the file, and its one `except` is explicit and
documented. One finding is filed as a new issue (non-blocking): **F-1 (P3)** —
the plan C7 ID3v1 rule ("existing ID3v1 blocks are updated, never added")
currently holds only by the pinned mutagen's *default* and has no regression
test; it is pinned with an explicit `v1=1` save argument and three tests.

Process note: the bead is labelled `model:opus-5.5` but this review ran on
Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed (same mismatch `dnl.4`, `dnl.6`,
`8su.6` and `dnl.8` recorded).

## What the module does (and how it maps to the plan and the spec)

Sources compared line by line:

- Plan C7: `docs/WEB_UI_PLAN.md:179-194` ("Where metadata lives" `:180-184`;
  Decision `:186-189`; "Writes are supported for mp3 and m4a only" `:190-192`;
  "ID3: keep the file's existing ID3 version. Files with no ID3v2 tag get v2.3.
  Existing ID3v1 blocks are updated, never added." `:193-194`).
- mau.1 spec (the bead): `SUPPORTED_EXTS = frozenset({'mp3','m4a'})`; the
  8-entry `FIELD_MAP`; `UnsupportedFormat`; `write_fields(path, ext, changes)`
  (ext not supported → `UnsupportedFormat`, unknown field → `ValueError`, both
  before the file is opened; mp3 detects the ID3 version, no tag → v2.3,
  `id3v23=(version is v2.3 or no tag)`; None clears); `read_fields(path)` via
  MediaFile; an import-boundary rule (mediafile → writer only; mutagen →
  tag_reader + writer only).
- Plan §6.1 `docs/WEB_UI_PLAN.md:302-322` and §6.3 `:349-381` (where the writer
  is called: the retag op, P5-3 = mau.4) and §11 test strategy `:650-668`.

Mapping (spec/plan item → code → status):

| Contract item | Code | Status | |
|---|---|---|---|
| `SUPPORTED_EXTS = frozenset({'mp3','m4a'})` | `writer.py:27` | match, verbatim | |
| `FIELD_MAP` = the 8 fields the DB stores (plan §5 `files` columns `:212-215`) | `writer.py:30-39` (artist→artist, album_artist→albumartist, album, title, track_number→track, disc_number→disc, year, genre) | match — the mediafile attribute names are correct for 0.17.0 (verified by the passing round-trip test and by the probes below) | |
| `UnsupportedFormat` raised for ext not in `SUPPORTED_EXTS` | `writer.py:42-43`, raised `:76-77` (after a casefold, `:75`) | match — raised before the file is opened (`:81`); a rejected write touches nothing (tested `test_writer.py:136-141`, bytes compared) | |
| unknown field → `ValueError` | `writer.py:78-80` | match — raised before the open; file untouched (tested `:144-149`) | |
| mp3: detect the existing ID3 version (no tag → v2.3), `id3v23=(v2.3 or no tag)` | `_id3v23` `writer.py:46-57` (`ID3(path).version` `:54`; `except ID3NoHeaderError: return True` `:55-56`; `version[:2] == (2, 3)` `:57`), used in `_open` `:62` | match — verified empirically: v2.4 stays v2.4, v2.3 stays v2.3, untagged → v2.3 (the three tests `:104-124` plus probe P1 below); one documented interpretation noted under "Considered and not filed" (v2.2 → v2.4) | |
| set each mapped attr (None clears); `save()` | `writer.py:82-84` | match — None-clear and round-trip tested for both formats (`:71-83`, `:56-65`) | |
| `read_fields(path) -> dict` via MediaFile, keys = FIELD_MAP keys | `writer.py:87-95` | match, verbatim shape; absent values are None (docstring `:90-92`) | |
| Never called on a library file directly; callers pass the temp copy (P5-3) | module docstring `writer.py:4-7`; the only current importer of the package is its own `__init__.py` (grep over `src/` finds none) | match — the contract is documented; first caller is the retag op (mau.4), whose spec mandates copy→write→verify | |
| Import boundary: mediafile → writer only; mutagen → tag_reader + writer only | `tests/test_import_boundaries.py:46-61` (AST scan of all of `src/organize_music`, `file:lineno` in the failure) | match — the spec's "a new test" option; test files are exempt by design (docstring `:9`) | |
| audio_hash unchanged after a write (spec test list) | `test_writer.py:89-98` | match — both formats, `audiohash.audio_hash` before/after equal | |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in organize_music-mau.1 and compare the
   code line by line.** [x] Plan C7 (`WEB_UI_PLAN.md:179-194`) and the full
   mau.1 spec mapped against `tags/writer.py` in the table above; every spec
   sentence matches (API shapes, FIELD_MAP contents, the two refusals, the
   ID3-version logic, None-clears). One documented interpretation (v2.2) and
   one gap (F-1) recorded below.
2. **Every state transition has a crash-matrix test (FaultyFs before and after
   each fs call) followed by recovery and assert_consistent, where the module
   performs disk changes.** [x] N/A at this layer, for two reasons. (a) The
   module has no state machine: its one disk change is a single in-place
   `mf.save()` (`writer.py:84`, after the in-process `setattr` loop `:82-83`)
   — there is no planned→…→committed transition to sweep, and no recovery to
   run: a torn save can only corrupt the file it was pointed at, which by
   contract (`writer.py:5-6`) is the op's own temp copy. (b) The crash-matrix
   convention is defined over `FsOps` — `FaultyFs` dispatches only the nine
   FsOps method names (`tests/support/faulty_fs.py:58-73`) and raises
   `SimulatedCrash` (a `BaseException`, `:76-83`) — and the writer uses
   neither `FsOps` nor those calls; its I/O happens inside mediafile/mutagen
   (an `open(..., "rb+")` in-place rewrite,
   `.venv/.../mutagen/_util.py:251`), which `FaultyFs` cannot intercept. The
   plan puts the mandatory crash matrix on the *op kinds* (§11
   `WEB_UI_PLAN.md:655-661`: "mandatory for every op kind"); the retag op's
   spec (mau.4) names exactly that suite: "crash matrix over every fs call
   before/after" plus post-write verification (fields re-read equal `after`,
   tmp audio hash equals `expect_audio_hash`, `WEB_UI_PLAN.md:363`) and
   `discard_temp` on verification failure (mau.4 spec).  Evidence: `grep -rn
   "FsOps\|fsops" src/organize_music/tags/` → 0 hits.
3. **No code path can replace or delete a library file:
   `tests/test_no_unsafe_calls.py` passes and you searched the diff yourself
   for rename/replace/unlink/remove/rmtree/move.** [x]
   `tests/test_no_unsafe_calls.py` → 3 passed (this run; it AST-greps all of
   `src/organize_music` outside `fsops/`). Hand search of the full diff
   `git show f954b84` (385 lines, saved to `/tmp/mau1.diff`) for
   `rename|replace|unlink|remove|rmtree|move` → **0 matches** (grep exit 1).
   Beyond the source scan: the save itself cannot replace or delete — mutagen
   1.48.1 opens the existing file `rb+` and rewrites the tag bytes in place
   (`mutagen/_util.py:251`; `ID3.save` `mutagen/id3/_file.py:252-264`
   `insert_bytes`/`delete_bytes` around the v2 header, then `f.write(data)`;
   m4a rewrites the `moov/udta/meta/ilst` atoms in the open file,
   `mutagen/mp4/__init__.py:392-434`). Probes P1–P4 (below) show the **inode
   is preserved** across every write, in every ID3 state and both formats.
   Even if a caller pointed it at a library file (never happens by design),
   the result would be an in-place tag edit — the same class of change
   iTunes makes — not a replacement or deletion.
4. **Preconditions (path, size, mtime_ns, row_version) are checked before the
   first disk change.** [x] N/A at the writer level by design: preconditions
   live on the *operation* row (`expect_path/size/mtime_ns/row_version`,
   plan §5 `WEB_UI_PLAN.md:264-265`) and the engine checks them before its
   first disk change (§6.1 `:317-320`); for retag that is the
   planned→intent step (`§6.3:362` "precondition check; free space ≥ file
   size + 256 MiB reserve", repeated verbatim in the mau.4 spec). The writer
   is invoked mid-intent on `tmp` — a file the op itself just created with
   `copy_new` microseconds earlier (`§6.3:363`) — so there is no external
   state to re-check before the write; the op's post-write verification
   (fields re-read, tmp audio hash, recorded tmp size/mtime, `§6.3:363`) and
   the applied-step stat (`§6.3:366`) are the net, and a verification
   failure discards the tmp and fails the op with the original untouched
   (mau.4 spec). The writer's contract (temp copy only, `writer.py:4-7`) is
   what keeps it out of the precondition picture entirely.
5. **Errors are explicit and use the documented codes; no bare except, no
   `except: pass`, nothing swallowed.** [x] `tags/writer.py` contains exactly
   **one** `except` — `writer.py:55`: `except ID3NoHeaderError: return True` —
   the documented no-tag→v2.3 default (`_id3v23` docstring `:46-52`), not a
   swallow (it returns a value; the exception is named, not bare).
   `tests/test_no_silent_except.py` → passed (this run; it fails on any
   handler whose body is only `pass`/`...`). `grep -cE 'except\s*:'` over the
   diff → 0. The two refusals are explicit, named exceptions carrying the
   offending value in the message (`writer.py:77`, `:80`); library errors
   (unparseable file, write failure) propagate as mediafile/mutagen
   exceptions — never caught in this module. The plan §8 batch error codes
   (`errors.py`, `UNSUPPORTED_FORMAT` → 415 etc.) are mapped in the
   web/batch layers, which the §8 docstring says "later phases adopt"; the
   writer's documented errors for this phase are the two exceptions above,
   exactly as the mau.1 spec names them.
6. **Tests were written first and cover the failure cases listed in
   organize_music-mau.1 (collision, precondition failed, crash at each
   step).** [x] All six test groups the spec lists are present in
   `tests/tags/test_writer.py`: round-trip every field, both formats
   (`:56-65`); None clears (`:71-83`); audio_hash unchanged after writing
   (`:89-98`); v2.4 stays v2.4 (`:104-108`); v2.3 stays v2.3 (`:111-116`);
   untagged → v2.3 (`:119-124`); `.wma` → `UnsupportedFormat` (`:130-141`,
   including a bytes-identical no-touch check); unknown field → `ValueError`
   with the file untouched (`:144-149`); the import-boundary test
   (`tests/test_import_boundaries.py:46-61`). "Collision, precondition
   failed, crash at each step" are the §11 *op-level* categories (they
   attach to planners and routes, `WEB_UI_PLAN.md:662`); they are named in
   the retag op's spec (mau.4: "precondition mismatch → failed before any
   copy … crash matrix over every fs call before/after"), not in this
   primitive's spec. TDD ordering: the merged commit is a single squashed
   commit, so the red→green sequence is not auditable from the history
   (recorded; the spec's test list itself is what is checked here).
7. **Files are ≤ 200 lines, typed signatures, no dead code.** [x]
   `tags/writer.py` = **95** lines, `tags/__init__.py` = 17 (both under the
   200 new-file limit, `AGENTS_LOCAL.md` File limit block; the test files'
   149 and 61 lines are outside the `src/**/*.py` glob). Every signature is
   annotated: `_id3v23 (writer.py:46)`, `_open (:60)`,
   `write_fields (:66)`, `read_fields (:87)`; `FIELD_MAP` is typed
   `dict[str, str]` (`:30`). No dead code: each of the five `__all__` names
   is used or re-exported; `_id3v23` at `:62`, `_open` at `:81`; in the test
   file `_copy`/`_id3_version`/`FIXTURES`/`SAMPLE` are all used.

## Probes (this run, `/tmp/mau2/`)

Edge cases the suite does not cover (scripts and output below; run with
`.venv/bin/python /tmp/mau2/probeN.py`; library versions in the environment:
mediafile 0.17.0, mutagen 1.48.1):

- **P1 ID3 states and inodes** (`probe5.py`): the silence fixture is v2.4
  with **no** ID3v1 block. (a) v2.4 + an existing v1 block (created with
  `ID3.save(v1=2)`) → after `write_fields`: v2.4 kept, **v1 updated in place**
  (title "Old Title"→"The Title", artist "Old Artist"→"The Artist"), inode
  unchanged; (b) v2.4, no v1 → v1 **not added**, inode unchanged; (c) fully
  untagged → v2.3 added, no v1, inode unchanged; (d) v2.3 + v1 → v2.3 kept,
  v1 updated. Output: `1) after v2=(2,4,0) v1[title=b'The Title'] ino same:
  True`; `2) after … no-v1 ino same: True … v1 added? False`;
  `3) after v2=(2,3,0) no-v1 … v1 added? False`;
  `4) after v2=(2,3,0) v1[title=b'The Title']`.
- **P2 where v1 handling comes from** (`probe4.py`): `ID3.save(v1=2)` on a
  fixture with TIT2/TPE1 set did append the v1 block; `find_id3v1` then
  reports `offset=-128`. The default `v1=1` path (`mutagen/id3/_file.py:224`
  docstring: "if 1, ID3v1 tags will be updated but not added"; `__save_v1`
  `:284-292`) is what mediafile's save exercises: mediafile 0.17.0's
  `MediaFile.save` (`mediafile/__init__.py:254-270`) forwards no v1 kwarg at
  all, so the C7 rule holds *by the library's default*.
- **P3 unicode through the writer** (`probe6.py`): CJK, umlauts, em-dash,
  ellipsis and an emoji round-trip exactly through
  `write_fields`→`read_fields` on v2.4, v2.3 (via `update_to_v23`) and m4a:
  `mp3-v24 OK / mp3-v23 OK / m4a OK` (no mismatches).
- **P4 the proposed fix shape** (`probe7.py`): `mf.save(v1=1)` through
  mediafile works for mp3 (existing v1 updated, none added when absent) but
  is **rejected for m4a** (`MP4Tags.save() got an unexpected keyword
  argument 'v1'`, `mutagen/mp4/__init__.py:392`) — the F-1 fix must pass it
  on the mp3 branch only.

## Quality gate

This run (repo at `origin/main` `f954b84` + this review's doc):
`.venv/bin/ruff check .` → All checks passed;
`.venv/bin/ruff format --check .` → 285 files already formatted;
`.venv/bin/pytest -q` → **1311 passed, 2 skipped, 5 warnings** (27.64 s; the
skips are the opt-in e2e mark). `tests/tags/test_writer.py` → 12 passed;
`tests/test_import_boundaries.py` → 2 passed;
`tests/test_no_unsafe_calls.py` → 3 passed;
`tests/test_no_silent_except.py` → 4 passed (the four together: 21 passed,
0.32 s, this run).

## Findings

**F-1 (P3, non-blocking) — the C7 ID3v1 rule rests on the pinned mutagen's
default and has no test; filed as `organize_music-01m`.**
Plan C7 `WEB_UI_PLAN.md:194`: "Existing ID3v1 blocks are updated, never
added." `writer.py` never passes a v1 option: `mf.save()` (`writer.py:84`)
reaches mutagen's `ID3.save(v1=1, …)` default (`mutagen/id3/_file.py:224-237`:
"if 1, ID3v1 tags will be updated but not added"; the branch in `__save_v1`
`:288-292`), because mediafile 0.17.0's `MediaFile.save`
(`mediafile/__init__.py:254-270`) forwards no v1 kwarg itself. The behavior is
therefore **correct today** (probe P1a: an existing v1 block is rewritten
in place — title/artist/genre — and never appended, inode preserved) but is
pinned by nothing: no test asserts either direction, and a dependency upgrade
that changes the default (`v1=0` would *delete* existing v1 blocks, `v1=2`
would *add* them to v1-free files — both violate C7) would regress silently.
Fix (shape validated by probe P4): pass `v1=1` explicitly on the **mp3** save
in `write_fields` (m4a's `MP4Tags.save` takes no `v1`, probe P4), plus three
regression tests: existing v1 → updated not removed; no v1 → not added;
untagged → v2.3 and no v1. P3: the current behavior is verified correct, so
this is a hardening/test gap, not wrong behaviour; it does not block the next
phase (mau.4) — worst case if an upgrade landed first is a duplicate or
stale v1 tag (metadata fidelity), never data loss. Precedent:
`organize_music-5gx` (phase 3) pinned the mp3_range tag layouts to mutagen
the same way.

## Considered and not filed

- **v2.2 files become v2.4** (`_id3v23` returns False for any non-v2.3
  version, `writer.py:57`): C7's "keep the file's existing ID3 version" is
  implemented per the merged mau.1 spec, which defines exactly this mapping
  ("`id3v23=(version is v2.3 or no tag)`") — the spec, not the plan sentence,
  is the contract the code was reviewed against, and it matches. v2.2 tags
  are pre-2000s relics; if the owner wants v2.2 preserved verbatim, that is a
  spec change, not a bug.
- **Open→save race window** (`writer.py:81` parses, `:84` rewrites; a
  concurrent external change in between would be clobbered): the writer's
  contract is that its argument is the op's own single-owner temp copy
  (`writer.py:4-7`), and the retag op verifies the tmp after the write
  (`§6.3:363`) — the window is not reachable through the sanctioned path.
- **`read_fields` has no ext gate** (it will happily read tags from a .wma
  via MediaFile): C7 restricts *writes* to mp3/m4a; the spec defines
  `read_fields` verbatim as "via MediaFile, keys = FIELD_MAP keys", and the
  scanner's read path is `tag_reader.py`. No plan sentence is violated.
- **The `UnsupportedFormat` message echoes the caller's original case**
  (`writer.py:77` uses `ext`, the check `:75` uses `ext_l`): cosmetic.
