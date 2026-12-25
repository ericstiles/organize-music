# Review: Audio hasher (8su.5)

Paired review of `organize_music-8su.5` (the audio hasher, plan C3, P3-3:
`src/organize_music/audiohash/hasher.py` plus `tests/audiohash/test_hasher.py`;
PR #144, feature commit `3901978`, merged 2026-12-25). The review target is the
code as it is on `origin/main` after 8su.5 landed (the diff `3901978`: 3 files,
283 insertions / 5 deletions — `hasher.py` +121, `test_hasher.py` +153,
`audiohash/__init__.py` +9/−5 (16→20 lines) — all read line by line). At review
time `origin/main` is `30d226e` (8su.5 plus one unrelated `ex1` fix); the 8su.5
change is unchanged from its merge. Catalogue id P3-3-R.

Reviewer: this Hermes run (model Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed).
The issue carries the label `model:opus-5.5`; this run used Qwen3.8-27B, so the
verdict is offered for the human reviewer to confirm under the intended model,
not as a binding Opus sign-off (flagged below as finding F-1, not a code
finding). Same situation as the 8su.2 and 8su.4 reviews.

## Verdict

**Approve.** No safety findings, nothing blocks the next phase (8su.7 "Hash job"
and 8su.10 "End-of-phase review: Phase 3"). Unlike the two pure range modules it
consumes (8su.1, 8su.3), this module *does* touch the filesystem — but only to
open a file **read-only** (`"rb"`) and stream its bytes into a digest: it
performs **no disk change** (no write, move, rename or delete) and **no DB
access**. So the no-replace/no-delete invariant and the crash-matrix /
precondition-ordering checklist items all resolve to "read-only: no disk change
in this module" (evidence in the checklist). The module matches the contract
quoted in 8su.5 and plan C3 exactly — no drift. Its single `except`
(`HashRangeError` → whole-file fallback) is the spec's own required behavior, not
a swallowed error. One process finding (model label, F-1); five
considered-and-not-filed notes.

## What the module does (and how it maps to the plan and the contract)

`audio_hash(path, ext)` (`hasher.py:101`) is the single function that produces
the song hash used for duplicate detection and the tag-write corruption check.
It opens `path` read-only, computes the audio-payload range(s) (via
`payload_range` for mp3, `mdat_ranges` for m4a) and streams a 128-bit BLAKE2b
digest over them in 1 MiB chunks. For an mp3 or m4a it returns `(hex, 'audio')`;
for any other extension, or when the payload range is ambiguous
(`HashRangeError`), it returns `(hex, 'file')` for a whole-file digest.
`OSError` propagates.

- **Kind dispatch** (`:113-114`): `ext_l = ext.lower()`; `if ext_l in
  AUDIO_KINDS` (`AUDIO_KINDS = {"mp3", "m4a"}`, `:29`) → the 'audio' path;
  otherwise the 'file' path (`:121`).
- **The 'audio' path** (`:115-120`): `path.open("rb")` (`:116`) then
  `_digest_ranges(f, _payload_ranges(f, ext_l))` (`:117`).
- **`_payload_ranges`** (`:70-92`): probes the size from the open handle
  (`f.seek(0, os.SEEK_END)`, `:79`); for mp3 reads the 256-byte head and tail
  windows (`_HEAD`/`_TAIL`, `:35-36`) and calls `payload_range` (`:85`, one
  range); for m4a hands a `read_at` reader (`:88-90`) to `mdat_ranges` (`:92`,
  one range per top-level `mdat` atom).
- **`_digest_ranges`** (`:41-59`): BLAKE2b-128 (`digest_size=16`, `:49`) over
  each `(start, end)` range, seeking to `pos` and reading up to `_CHUNK`
  (1 MiB, `:32`) bytes at a time (`:53-58`); a short read breaks (fail-open,
  `:55-56`).
- **The 'file' path** (`:95-98`, `_whole_file_hash`): `path.open("rb")` then
  `_digest_whole` (`:62-67`, BLAKE2b-128 from the current position to EOF in
  1 MiB chunks).
- **The `HashRangeError` fallback** (`:118-120`): an ambiguous payload is not an
  error — the `with` closes the 'audio' open, and `_whole_file_hash` (`:120`)
  re-opens the file and digests it whole → `(hex, 'file')`.

Line-by-line against the contract quoted in 8su.5 ("What to do") and plan C3
(`WEB_UI_PLAN.md:88-96`; catalogue row P3-3, `WEB_UI_ISSUES.md:89`):

| Contract element | Code | Match |
|---|---|---|
| `AUDIO_KINDS = {'mp3', 'm4a'}` | `hasher.py:29` | ✓ |
| `def audio_hash(path: Path, ext: str) -> tuple[str, Literal['audio','file']]` | `hasher.py:101` (via `HashKind = Literal["audio","file"]` `:38`) | ✓ |
| "mp3/m4a: BLAKE2b(digest_size=16) over payload ranges read in 1 MiB chunks → (hex, 'audio')" | `:115-120`; `_digest_ranges:49` `digest_size=16`; chunk `_CHUNK = 1<<20` `:32`, `min(_CHUNK, end-pos)` `:54`; ranges from `_payload_ranges:70` | ✓ |
| "on HashRangeError for mp3/m4a → whole-file BLAKE2b-128 → (hex, 'file')" | `:118-120` `except HashRangeError: return _whole_file_hash(path)`; `_whole_file_hash:95-98`; `_digest_whole:62-67` | ✓ |
| "… or any other ext → whole-file BLAKE2b-128 → (hex, 'file')" | `:121` fall-through `return _whole_file_hash(path)` | ✓ |
| "OSError propagates" | the only `except` is `HashRangeError` (`:118`); `OSError` from `open`/`read` propagates; docstring `:11-12`, `:110-111` | ✓ |
| "No DB writes" | no `db.`/`sqlite`/`migrate`/`backup` reference in `hasher.py` (grep: no match); the `os` import (`:18`) is used only for `os.SEEK_END` (`:79`) | ✓ |
| Plan C3: "hash_kind='audio' for mp3 and m4a: BLAKE2b-128 over the audio payload only" | 'audio' kind for `ext in AUDIO_KINDS`, digest over the tag-free range(s) | ✓ |
| Plan C3: "hash_kind='file' (whole file) for every other format. Groups never mix kinds." | 'file' kind for other exts / on `HashRangeError`; the returned `kind` is stored by the P3-4 hash job, which groups by `hash_kind` — "groups never mix kinds" is the DB/job layer's job, not the hasher's | ✓ |
| Plan C3: "After the tool's own tag write, the retag step … requires the audio hash to equal the old one" | the hasher returns a stable, tag-insensitive 'audio' digest (probes P1/P2); the corruption check itself is the P5-1 tag writer's job | ✓ (downstream consumer) |

No drift found. Three interpretation notes, recorded for the reviewer, none a
deviation from the contract's intent:

- **`os` is imported for a constant, not a syscall.** `hasher.py:18`
  `import os` is used only at `:79` for `os.SEEK_END` (a seek constant) to probe
  the file size. A hand search for `os.rename|os.replace|os.remove|os.unlink|
  shutil` in the new src code returns 0 matches; the read goes through the
  stdlib file object's `.seek`/`.read`. No `pathlib` mutation method
  (`.rename`/`.replace`/`.unlink`) is called.
- **The size is probed from the open handle, not a prior `stat`.**
  `_payload_ranges:79` gets the size via `f.seek(0, os.SEEK_END)` on the same
  handle it later reads. That is the right call for a single open (no extra
  `stat`, and the size and the reads share one open), but it means the size
  probe and the digest reads come from the same open — see the fail-open note in
  *Considered*.
- **The 'audio' fallback re-opens the file.** On `HashRangeError` the first open
  is closed by the `with` (`:116`) and `_whole_file_hash` (`:120`) opens the
  file a second time. A minor inefficiency, not a correctness or safety issue
  (both opens are read-only). See *Considered*.

## Checklist (every item answered, with evidence)

- **Read the plan sections quoted in 8su.5 and compare the code line by
  line.** Plan C3 (`WEB_UI_PLAN.md:88-96`) and the catalogue row
  (`WEB_UI_ISSUES.md:89`) were read; the mapping table above covers the full
  contract against `hasher.py` with line references, and the whole `3901978`
  diff (3 files, 283 insertions) was read line by line. The three
  interpretation notes above are documented, not drift.

- **Every state transition has a crash-matrix test (FaultyFs before/after each
  fs call) followed by recovery and assert_consistent, where the module performs
  disk changes.** N/A: the module performs **no disk change** — it opens each
  file read-only (`"rb"`, `:97`, `:116`) and streams bytes into a BLAKE2b
  digest; it writes, moves, renames or deletes nothing and mutates no state.
  (The FaultyFs crash-matrix pattern is for mutation atomicity; there is no
  mutation here to matrix.) The only filesystem operation is a read. Evidence:
  `pytest -q tests/test_no_unsafe_calls.py` → 3 passed (this run); a grep of the
  new src code for mutation calls returns 0 (next item).

- **No code path can replace or delete a library file.**
  `pytest -q tests/test_no_unsafe_calls.py` → **3 passed** (this run). A hand
  search of the full `3901978` diff (case-insensitive
  `rename|replace|unlink|remove|rmtree|shutil|os\.`) over the *source* file
  found one match, `size = f.seek(0, os.SEEK_END)` (`hasher.py:79`) — a
  read-seek constant, not a mutation. The remaining `shutil` hits are all in the
  *test* file (`shutil.copy` of a fixture into `tmp_path`), which the guard does
  not scan (it scans `src/organize_music` only) and which never touches a
  library file. The hasher's only filesystem calls are `path.open("rb")` and
  `f.seek`/`f.read` (read-only). No code path can replace or delete a library
  file.

- **Preconditions (path, size, mtime_ns, row_version) are checked before the
  first disk change.** N/A on two counts: (1) the module makes **no disk
  change** (read-only), so there is no "first disk change" to gate; and (2)
  precondition checking is a **P3-4 (hash job) layer responsibility**, not the
  hasher's — the 8su.5 spec fixes the signature as `audio_hash(path, ext)` and
  states "No DB writes," so the hasher is a pure read+hash primitive taking a
  path and an extension and returning a digest. The hash job (8su.7) reads the
  DB row, checks the validity stamp `(hash_size, hash_mtime_ns)` (plan C3), and
  calls the hasher; it is that layer that compares path/size/mtime/`row_version`
  before and after. (The 8su.4 review's parenthetical "P3-3 checks size/mtime
  preconditions before reading" is thus really a property of the P3-4 job that
  consumes this function, not of the hasher itself.)

- **Errors are explicit and use the documented codes; no bare `except`, no
  `except: pass`, nothing swallowed.** The new code has exactly **one**
  `try`/`except`: `audio_hash:115-120`, `except HashRangeError:` — not a bare
  except, not `except: pass`, and its body (`:120`) performs a real action (the
  spec-required whole-file fallback), so nothing is swallowed. `HashRangeError`
  is the typed range error raised by the pure range modules
  (`mp3_range.py:102`, `mp4_ranges.py:50-76`) with descriptive messages.
  `OSError` is *not* caught and propagates (probe P4: a missing file raises
  `FileNotFoundError`). The plan's API-level error codes
  (`WEB_UI_PLAN.md:535-548`) live in `errors.py` at the API layer; a read-only
  hashing primitive that raises a typed range error (mapped to whole-file
  fallback) and propagates `OSError` (the P3-4 job maps that to `IO_ERROR`,
  §8) is the pattern the plan prescribes for pure modules.

- **Tests were written first and cover the failure cases listed in 8su.5
  (collision, precondition failed, crash at each step).** PR #144's body pastes
  the RED run: `test_hasher.py` failed collection with
  `ImportError: cannot import name 'AUDIO_KINDS' from 'organize_music.audiohash'`
  before the implementation existed. All five cases 8su.5 listed to write first
  are present in `tests/audiohash/test_hasher.py`: mp3 title edit keeps the
  'audio' hash (`test_mp3_title_edit_keeps_audio_hash`), m4a title edit
  (`test_m4a_title_edit_keeps_audio_hash`), `.wav`-named → 'file'
  (`test_wav_named_file_gets_file_kind`), corrupt mp3 header → 'file'
  (`test_corrupt_mp3_header_falls_back_to_file`) — plus
  `test_mp3_audio_hash_excludes_the_tag`, `test_digest_is_128bit_hex`,
  `test_mp3_payload_over_1mib_hashes_by_chunks`,
  `test_m4a_multiple_mdat_atoms_are_concatenated`, `test_audio_kinds_contract`
  (9 tests). The checklist's generic "collision, precondition failed, crash at
  each step" maps to: the corrupt/over-long header case (collision-ish:
  `test_corrupt_mp3_header_falls_back_to_file`), the precondition/ambiguous-range
  case (same test, `HashRangeError` → 'file'), and "crash at each step" is N/A
  (a read-only function has no disk step to crash mid-write). One gap, noted in
  *Considered*: the spec's "OSError propagates" behavior is implemented (probe
  P4) but has no dedicated test.

- **Files are <= 200 lines, typed signatures, no dead code.** `wc -l` at
  `3901978`: `hasher.py` **121** (new file, under the 200 limit),
  `audiohash/__init__.py` 16 → **20** (+4 on an existing file, under the
  +15-line ratchet; this review's own diff touches no `src/` file, so the
  file-limit check is unaffected), `test_hasher.py` 153. Every function is fully
  typed (`:41`, `:62`, `:70`, `:88` (nested `read_at`), `:95`, `:101`). No dead
  code: branch coverage on `hasher.py` this run is **97% (56 stmts, 12
  branches)** with the single miss `:55-56` — the defensive `if not data: break`
  EOF guard, a reachable safety net (probe P5) that the stable-fixture tests do
  not fire, not unreachable code. All three module constants are used (`_CHUNK`
  `:32` at `:54`,`:65`; `_HEAD`/`_TAIL` `:35-36` at `:82`,`:83-84`) and
  `__all__` (`:26`) matches the public names.

## Probes (this run, `/tmp/review_8su6_probe.py`)

```.venv/bin/python /tmp/review_8su6_probe.py` → 8 passed, 0 failed:

PASS  P1 mp3: title edit keeps 'audio' hash; whole-file differs  [kind audio/audio; audio a==b True]
PASS  P2 m4a: title edit keeps 'audio' hash; whole-file differs  [kind audio/audio; audio a==b True]
PASS  P3 varied-bytes >2 MiB payload: chunked digest == whole-read digest  [kind audio; match True; len 2097408]
PASS  P4 missing file -> OSError (FileNotFoundError) propagates  [raised FileNotFoundError]
PASS  P5 mp3 short-read is fail-OPEN (digests present bytes; no error)  [short==blake(actual) True]
PASS  P6 m4a short-read is fail-CLOSED (HashRangeError, no silent range)  [raised HashRangeError]
PASS  P7 corrupt mp3 -> 'file' whole-file digest (byte-exact)  [kind file; match True]
PASS  P8 AUDIO_KINDS == {'mp3','m4a'}; digest is 32 hex chars (128-bit)  [AUDIO_KINDS {'mp3', 'm4a'}]
```

- **P1/P2** re-verify plan C3's core stability property independently of the
  committed tests: editing the title of a copy (mutagen `TIT2` / `©nam`) leaves
  the 'audio' hash unchanged while the whole-file bytes and hash differ.
- **P3** a 2,097,408-byte payload of *varied* bytes (`bytes(range(256))*8193`,
  not a 1 MiB multiple) digests identically chunked and whole — the committed
  test uses a uniform byte, so this is a stronger chunk-boundary check.
- **P4** a missing file raises `FileNotFoundError` (an `OSError`) — the spec's
  "OSError propagates" holds (untested by the 9 committed tests).
- **P5/P6** contrast the two range readers under a short read (probe the mp3
  range `end` past the real EOF; feed `mdat_ranges` a stale-large size plus a
  short reader): mp3 is fail-OPEN (`:55-56` digests the bytes present), m4a is
  fail-CLOSED (`HashRangeError` → whole-file fallback). See *Considered*.
- **P7** a corrupt (over-long ID3v2 header) mp3 falls back to a byte-exact
  whole-file digest of kind 'file'.
- **P8** `AUDIO_KINDS == {"mp3","m4a"}` and every digest is 32 hex chars
  (128-bit BLAKE2b).

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . &&
.venv/bin/pytest -q` on `bd/organize_music-8su.6` (from `origin/main`
`30d226e`), run under the project venv (Python 3.13.5, ruff 0.17.7,
pytest 9.2.0):

```
ruff check .          -> All checks passed!
ruff format --check . -> 208 files already formatted
pytest -q             -> 872 passed, 1 skipped, 5 warnings in 15.75s
```

The 1 skip is the case-sensitive-filesystem skip in
`tests/fsops/test_primitives.py:80` (runs on exFAT/APFS) — pre-existing and
unrelated. The 5 warnings are third-party deprecations — pre-existing and
unrelated (same as the 8su.2 and 8su.4 reviews recorded). No `src/` file is
touched by this review, so the file-limit check is unaffected; branch coverage
on `hasher.py` is 97% (56 stmts, 12 branches, 1 miss at `:55-56`), re-verified
this run.

## Findings

**F-1 (process, not a code finding).** The issue is labelled
`model:opus-5.5`; this run is Qwen3.8-27B. The verdict is offered for the human
reviewer to confirm under the intended model. Same as the 8su.2 review (its
F-2) and the 8su.4 review (its F-1).

## Considered and not filed

- **mp3 short-read is fail-open (`:55-56`), m4a is fail-closed (probe P5 vs P6).**
  The mp3 range reader breaks and hashes the bytes actually present if a read
  returns fewer bytes than the range's `end` (a file that shrank between the
  size probe `:79` and the digest read); the m4a reader is fail-closed (a short
  read misdecodes the box walk → `HashRangeError` → whole-file fallback). Not a
  defect: per plan C4 the only writer holds the process-wide writer lock, so the
  single hash job cannot race an internal write; an external concurrent
  truncation is caught by the validity stamp `(hash_size, hash_mtime_ns)` at
  reconciliation (plan C3) and by the retag corruption check, and the read-only
  nature means no data is lost or altered either way. The in-practice window is
  effectively zero and the result self-heals. A cosmetic robustness asymmetry,
  not worth a bead (consistent with the 8su.4 short-read note).

- **"OSError propagates" is implemented but has no dedicated test (probe P4).**
  The 8su.5 spec states "OSError propagates"; the code is correct (the only
  `except` is `HashRangeError`, `:118`), but none of the 9 committed tests
  exercises an unreadable/missing file. A one-line test
  (`with pytest.raises(FileNotFoundError): audio_hash(tmp_path/"nope.mp3",
  "mp3")`) would pin the spec'd behavior. Low; the behavior is trivially
  correct and the P3-4 job's `IO_ERROR` mapping depends on it. Recommend a test;
  not a blocking bead.

- **The 'audio' fallback re-opens the file (interpretation note 3).** On
  `HashRangeError` the first open is closed by the `with` (`:116`) and
  `_whole_file_hash` (`:120`) opens the file a second time. A second read-only
  open, a negligible inefficiency; both opens see the same bytes for a stable
  file, so the result is identical. Not worth a bead.

- **`test_hasher.py` uses `shutil.copy` (of a fixture into `tmp_path`), which
  the guard does not scan.** `tests/test_no_unsafe_calls.py` greps
  `src/organize_music` only (its `SRC` is the package root), so a test helper's
  `shutil.copy` is never a guard target; `shutil.copy` is also not in the guard
  pattern set (only `shutil.move`/`shutil.rmtree`). The copies target
  `tmp_path`, never a library file. No action needed.

- **`audiohash/__init__.py` is not in 8su.5's "Files" list.** The export the
  commit adds (`:10`, `:14` — `AUDIO_KINDS`, `audio_hash`) is required for the
  package public API (`__all__` is the API; the tests import
  `from organize_music.audiohash import AUDIO_KINDS, audio_hash`), and PR #144's
  body documents it. Same pattern as 8su.1 and 8su.3 (each landed its
  `__init__` exports alongside the module).
