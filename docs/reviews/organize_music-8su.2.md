# Review: Audio hash: mp3 payload range (8su.1)

Paired review of `organize_music-8su.1` (the mp3 audio-payload range, plan C3,
P3-1: `src/organize_music/audiohash/mp3_range.py` plus
`tests/audiohash/test_mp3_range.py`; PR #140, feature commit `fded216`, merged
2026-12-25). The review target is the code as it is on `origin/main`
`b4b511c` after 8su.1 landed (the diff `fded216` adds exactly four files —
`audiohash/__init__.py` +13, `mp3_range.py` +103,
`tests/audiohash/__init__.py` +1, `test_mp3_range.py` +172, 289 insertions
total, all read line by line). Catalogue id P3-1-R.

Reviewer: this Hermes run (model Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed).
The issue carries the label `model:opus-5.5`; this run used Qwen3.8-27B, so the
verdict is offered for the human reviewer to confirm under the intended model,
not as a binding Opus sign-off (flagged below as finding F-2, not a code
finding). Same situation as the b8p.25 and b8p.27 reviews.

## Verdict

**Approve.** No safety findings, nothing blocks the next phase (8su.5 "Audio
hasher" and 8su.10 "End-of-phase review: Phase 3"). The module matches the
contract quoted in 8su.1 and plan C3 exactly — one guard that the contract text
cannot implement literally (a head shorter than 10 bytes) is documented in the
code and pinned by a test (interpretation note below, not a drift); the module
performs no file I/O, so the no-replace/no-delete invariant, the crash matrix
and the precondition ordering all resolve to "no disk change in this module"
(evidence in the checklist). Its one error is the explicit `HashRangeError`.
The synthetic tests are self-consistent with the reader's layout assumption —
the only thing pinning both to the real-world APEv2/ID3v2 layouts is PR #140's
one-off mutagen cross-check, which is not committed (finding F-1, low, filed
as `organize_music-5gx`, not a safety finding).

## What the module does (and how it maps to the plan and the contract)

`payload_range(head, tail, size)` (`mp3_range.py:84-103`) is pure: it takes
the file's head (first 10 bytes or the whole shorter file), tail (last 256
bytes or the whole shorter file) and total size, and returns the
`(start, end)` range of the audio payload.

- `start` (`:95-99`): `0` unless the head begins with `ID3` and is at least
  10 bytes, in which case `10 + syncsafe(head[6:10])`
  (`_syncsafe_size`, `:43-50`, 7 bits per byte), plus a further 10 when the
  header's flag byte has bit 4 set (`head[5] & 0x10`, the v2.4 footer marker).
- `end` (`:100` → `_skip_trailing_tags`, `:64-81`): starts at `size`;
  subtracts 128 when the last 128 bytes begin with `TAG` (with the
  `size >= 128` guard, `:70-71`); then takes the 32-byte block ending exactly
  at `end` in tail coordinates (`:74-78` — `k = size - end` is the 0 or 128
  bytes between `end` and the file end) and, if it begins with `APETAGEX`,
  subtracts its total: little-endian `tag_size` @12 plus 32 when flags @20
  have bit 31 set (`_ape_total`, `:53-61`).
- `start >= end` raises `HashRangeError` with an explicit message naming
  start, end and size (`:101-102`).

Line-by-line against the contract quoted in 8su.1 ("What to do") and plan C3
(`WEB_UI_PLAN.md:88-96`; catalogue row P3-1, `WEB_UI_ISSUES.md:87`):

| Contract element | Code | Match |
|---|---|---|
| `class HashRangeError(ValueError)` | `mp3_range.py:39-40` | ✓ |
| `def payload_range(head: bytes, tail: bytes, size: int) -> tuple[int, int]` | `:84` — exact signature | ✓ |
| "head = first 10 bytes at least; tail = last 256 bytes (or whole file if smaller)" | Docstring `:87-89`; the `len(head) >= _ID3_BLOCK` guard at `:96` — see interpretation note | ✓ (interpretation documented) |
| "start: if `head[:3]==b'ID3'`: syncsafe size from `head[6:10]` + 10" | `:96-97` | ✓ |
| "+ 10 more if footer flag (`head[5] & 0x10`)" | `:98-99` | ✓ |
| "end: size" | `:69` | ✓ |
| "if tail ends with an ID3v1 block (`b'TAG'` at size-128) end -= 128" | `:70-71` (`tail[-128:-125] == b"TAG"`, guarded by `size >= 128`) | ✓ |
| "then if b'APETAGEX' footer precedes end, subtract its tag size (+32 if header flag set)" | `:72-81` + `_ape_total` `:53-61` (`tag_size @12`, `flags @20`, bit 31) | ✓ |
| "start >= end → HashRangeError" | `:101-102` | ✓ |
| "Lyrics3 is not handled (document it)" | Docstring `:12-13` | ✓ |
| "No file I/O here" | No `open`/`os.`/`pathlib`/`shutil` reference anywhere under `src/organize_music/audiohash/` (grep: no match) | ✓ |
| Plan C3: "for mp3, skip the ID3v2 header and footer, a trailing ID3v1 `TAG` block, and an APEv2 tag" | All three skips implemented exactly; nothing else touched | ✓ |

No drift found. Two interpretation notes, recorded for the reviewer, neither
a deviation from the contract's intent:

- **Short head (code `:96`).** The contract line reads
  "if `head[:3]==b'ID3'`: … `head[6:10]`"; a head shorter than 10 bytes would
  underflow the literal expression (`_syncsafe_size` indexes `value[0..3]`),
  so the contract's algorithm is not implementable verbatim for the
  "whole file if smaller" case it itself allows. The code's guard — a head
  under 10 bytes is treated as carrying no ID3v2 tag, `start` stays 0 — is the
  only sane reading and is correct: a valid ID3v2 header is exactly 10 bytes,
  so a file starting `ID3` and shorter than 10 bytes cannot contain one. The
  docstring documents it (`:87-88`) and
  `test_short_file_starting_with_id3_is_all_payload`
  (`test_mp3_range.py:168-172`) pins it.
- **No ID3v2 version validation.** The contract requires none and the code
  performs none. This is consistent: in v2.3 flag bit 4 is reserved (must be
  0 per the ID3v2 spec), so the footer addition the contract mandates cannot
  misfire on a conforming v2.3 header.

## Checklist (every item answered, with evidence)

- **Read the plan sections quoted in 8su.1 and compare the code line by
  line.** Plan C3 (`WEB_UI_PLAN.md:88-96`) and the catalogue row
  (`WEB_UI_ISSUES.md:87`) were read; the mapping table above covers the full
  contract against `mp3_range.py` with line references, and the whole
  `fded216` diff (4 files, 289 insertions) was read line by line. The two
  interpretation notes above are documented, not drift.

- **Every state transition has a crash-matrix test (FaultyFs before/after
  each fs call) followed by recovery and assert_consistent, where the module
  performs disk changes.** N/A: the module performs **no filesystem calls
  and has no state** — `mp3_range.py` contains no `open`/`os`/`pathlib`/
  `shutil` reference (grep: no match) and no module-level mutable state; the
  docstring says so (`:8-10`). There is no disk change in this module to
  matrix; the fs side (reading head/tail, range-hashing) belongs to the P3-3
  hasher (`organize_music-8su.5`), which will carry the matrix.

- **No code path can replace or delete a library file.**
  `pytest -q tests/test_no_unsafe_calls.py` → **3 passed** (this run). A hand
  search of the full `fded216` diff (342 lines) for
  `rename|replace|unlink|rmtree|shutil` returned **0 matches**; the diff adds
  exactly four files and changes nothing else. The only error path is a
  raised `HashRangeError` (`mp3_range.py:101-102`), which touches no
  filesystem at all.

- **Preconditions (path, size, mtime_ns, row_version) are checked before the
  first disk change.** N/A: the module makes no disk change and no DB access;
  it validates only its own internal preconditions (head length, magic
  markers, `start >= end`) on caller-supplied bytes. File-level preconditions
  (path, size, `mtime_ns`, `row_version`) are the P3-3 hasher's
  (`organize_music-8su.5`) to check before it reads or hashes a file.

- **Errors are explicit and use the documented codes; no bare `except`, no
  `except: pass`, nothing swallowed.** `mp3_range.py` has **zero** `except`
  clauses (grep: no match). The only error it raises is `HashRangeError`
  (`:39-40`, `:101-102`), the exception the contract itself defines, with a
  message that names `start`, `end` and `size`. Nothing is caught or
  swallowed anywhere in the module.

- **Tests were written first and cover the failure cases listed in 8su.1
  (collision, precondition failed, crash at each step).** PR #140's body
  pastes the RED run: the test file failed collection with
  `ModuleNotFoundError: No module named 'organize_music.audiohash'` before
  the implementation existed. All eight cases 8su.1 listed to write first
  are present in `tests/audiohash/test_mp3_range.py`: no tags (`:91`),
  ID3v2 only (`:98`), ID3v2 with footer (`:103`), syncsafe all-`0x7F` bytes
  (`:108`), ID3v1 only (`:121`), APEv2 with header (`:129`), APEv2 without
  header (`:135`), all combined (`:144`), plus `test_truncated_header_
  leaves_no_payload` (`:154`), `test_tag_covers_the_whole_file` (`:161`)
  and `test_short_file_starting_with_id3_is_all_payload` (`:168`). The
  checklist's "collision, precondition failed" maps to the overlap/tag-covers-
  file and short-head cases above; "crash at each step" is N/A (pure
  function, no steps to crash). This run independently re-verified the
  8su.1 acceptance criterion: branch coverage on `mp3_range.py` is
  **100% (41 stmts, 12 branches, 0 missing)** — exactly the PR's claim.

- **Files are <= 200 lines, typed signatures, no dead code.** `wc -l` at
  `fded216`: `mp3_range.py` **103** (new file, under the 200 limit),
  `audiohash/__init__.py` **13** (16 on current main after 8su.3 added the
  `mdat_ranges` export). Every function is fully typed
  (`_syncsafe_size(value: bytes) -> int` `:43`; `_ape_total(block: bytes)
  -> int` `:53`; `_skip_trailing_tags(size: int, tail: bytes) -> int` `:64`;
  `payload_range(head: bytes, tail: bytes, size: int) -> tuple[int, int]`
  `:84`). No dead code: all four functions are reachable from
  `payload_range`, all seven constants are used, and `__all__`
  (`:18`) matches the public names.

## Findings

**F-1 (low, robustness, not a safety finding).** The committed tests are
self-consistent with the implementation: the synthetic builders
(`test_mp3_range.py:32-44` for ID3v2, `:52-61` for APEv2) hardcode the same
field layout the reader assumes (`tag_size @12`, `flags @20`, syncsafe
`@6` — `mp3_range.py:34-36`, `:43-50`), so both could be wrong together
without any test failing. The only check pinning the layout to the
real-world APEv2/ID3v2 layouts is the one-off mutagen cross-check in
PR #140 ("an APEv2 tag and ID3v2 v2.3/v2.4 tags written by mutagen are
excluded byte-exactly"), which was a probe, not a committed test. Filed as
P3 `organize_music-5gx`: a permanent regression test module
(`tests/audiohash/test_mutagen_layout.py`) that writes tags with mutagen
(already a runtime dependency, `pyproject.toml:12`) and asserts
`data[start:end] == audio`. Not a safety finding (no observed misbehaviour;
the probe verified byte-exact exclusion), so it does not block 8su.5 or the
phase.

**F-2 (process, not a code finding).** The issue is labelled
`model:opus-5.5`; this run is Qwen3.8-27B. The verdict is offered for the
human reviewer to confirm under the intended model. Same as the b8p.25
review (its F-3) and the b8p.27 review (its F-2).

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . &&
.venv/bin/pytest -q` on `bd/organize_music-8su.2` (from `origin/main`
`b4b511c`), run under the project venv (Python 3.13.5, ruff 0.17.7):

```
ruff check .          -> All checks passed!
ruff format --check . -> 203 files already formatted
pytest -q             -> 860 passed, 1 skipped, 5 warnings in 15.95s
```

The 1 skip is the case-sensitive-filesystem skip in
`tests/fsops/test_primitives.py:80` (case-only rename primitives; runs on
exFAT/APFS) — pre-existing and unrelated. The 5 warnings are
`python_multipart`/opentelemetry deprecations in third-party code —
pre-existing and unrelated. `tests/audiohash/` (23, incl. the 11 mp3 cases)
and `tests/test_no_unsafe_calls.py` (3) are green; branch coverage on
`mp3_range.py` is 100% (41 stmts, 12 branches, 0 missing).
