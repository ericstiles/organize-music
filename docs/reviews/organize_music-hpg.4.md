# Review: Fingerprinter, fpcalc subprocess (hpg.3)

Paired review of `organize_music-hpg.3` (Fingerprinter: run fpcalc, return
`(fingerprint, duration)`, degrade gracefully; PR #167, merged into `main`
2026-12-26). Review target is the code on `origin/main` (`d0e9acf`), which
includes the follow-up fix `organize_music-ll4` (commit `5014388`, the
OSError readability pre-check raised by the PR #167 review pass). Files read
line by line: `src/organize_music/fingerprint/fingerprinter.py` (115 lines),
`src/organize_music/fingerprint/__init__.py` (11 lines),
`tests/fingerprint/test_fingerprinter.py` (243 lines, 12 tests).

## Verdict

**APPROVE.** No findings. The implementation matches the hpg.3 spec
(approach, invariants, edge cases, produces-for-downstream) sentence for
sentence in its merged state: one typed entry point
`fingerprint(path, ext, fpcalc_path="fpcalc")` that invokes
`fpcalc --json <file>` under a bounded subprocess and degrades to
`(None, None)` for every tool failure, while a file-read `OSError`
propagates (ll4's pre-check). No bare `except`, no swallowed error, no DB,
no tag reading, no new dependency, 115 lines (limit 200). Every checklist
item is ticked below with evidence. No new issue is filed; the dependent
`organize_music-hpg.5` (fingerprint job) is unblocked.

## What the diff does

Two commits, four new files (PR #167 diff: 344 insertions, 0 deletions; no
existing file changed):

- `fingerprint/__init__.py` (new, 11): re-exports `fingerprint`
  (`:9-11`, `__all__ = ["fingerprint"]`).
- `fingerprint/fingerprinter.py` (new, 115): `_TIMEOUT_S = 300.0` (`:30`);
  `_duration(meta)` (`:33-51`) — duration from fpcalc's `meta` object,
  accepting `file.length` (real fpcalc spelling), `file.duration`, and the
  documented top-level `length`/`duration`, rejecting booleans (`:47`) and
  non-finite/negative values (`:49`); `fingerprint(path, ext,
  fpcalc_path)` (`:54-115`) — audio-ext gate (`:80-81`), readability
  pre-check open (`:82-86`, ll4), `shutil.which` lookup (`:87-89`),
  `subprocess.run([resolved, "--json", str(path)], capture_output=True,
  text=True, timeout=_TIMEOUT_S)` (`:91-96`), degrade on
  `TimeoutExpired`/`FileNotFoundError` (`:97-103`), non-zero exit
  (`:104-105`), JSON parse failure (`:106-109`), non-dict payload
  (`:110-111`), missing/empty `fingerprint` field (`:112-114`), return
  `(raw, _duration(...))` (`:115`).
- `tests/fingerprint/__init__.py` (new, 1): package marker.
- `tests/fingerprint/test_fingerprinter.py` (new, 243): 12 tests; the
  `exec_base` session fixture (`:34-57`) probes for an executable temp base
  (noexec-tolerant, documented in the hpg.3 notes) and the fakes are small
  `#!/bin/sh` scripts on a temp `PATH` — no real fpcalc binary anywhere.

## Mapping (spec item → code → status)

Sources compared: hpg.3 description items 5 (in scope), 9 (tests first),
10 (approach), 11 (invariants), 12 (edge cases), 13 (produces for
downstream), and the hpg epic description (Chromaprint/fpcalc, absent on
the Pi, "the job can skip").

| Contract item | Code | Status |
|---|---|---|
| `fingerprint(path: Path, ext: str, fpcalc_path: str = "fpcalc") -> tuple[str \| None, float \| None]` | `fingerprinter.py:54-56` — exact signature | match |
| "Lowercase ext; if it is not an audio extension, return (None, None) (no fpcalc for art/unknown)" | `:80-81` (`AUDIO_EXTS`, a `frozenset` constant — `metadata.py:18`); pinned by `test_fingerprint_ignores_non_audio_ext` with a sentinel file proving fpcalc was never invoked (`test:139-155`) | match |
| "Check `shutil.which(fpcalc_path)`; if absent, return (None, None) (never raise)" | `:87-89`; `test_fingerprint_returns_none_when_fpcalc_missing` (`test:123-126`) | match |
| "Run `[fpcalc_path, '--json', str(path)]` via `subprocess.run` with a timeout, capturing stdout" | `:91-96` — invokes the `which`-resolved path (equivalent, no re-resolution) with `--json` and `str(path)`, `capture_output=True`, `timeout=_TIMEOUT_S` (300 s, `:30`); exact argv asserted by `test:119-120` | match |
| "On a non-zero exit or a parse failure of the JSON … return (None, None)" | `:104-105` (exit), `:106-109` (`JSONDecodeError`), plus `:110-111` (non-dict payload) and `:112-114` (missing/empty `fingerprint` field) — all pinned by tests (`test:158-165`, `:192-199`, `:202-211`) | match (stricter than required) |
| "Let a file-read OSError propagate (mirroring audio_hash, hasher.py:101-121)" | ll4 pre-check `:82-86` (open `rb` before the lookup, so a missing/unreadable file raises before fpcalc is involved); docstring `Raises` restated `:75-78`; `test_fingerprint_propagates_oserror_for_missing_file` (`test:226-230`) and `…_unreadable_file` (`test:233-243`, skipped under root). The original PR #167 missed this — caught by its review, fixed in `5014388`; the merged state satisfies the contract | match (fix included) |
| "__init__.py re-exports fingerprint" | `__init__.py:9-11` | match |
| "Keep it subprocess-only (no DB, no tags), typed, <= 200 lines" | imports are `json`, `math`, `shutil`, `subprocess`, `pathlib.Path` and the `AUDIO_EXTS` constant (`metadata.py:18`, a plain `frozenset`; `metadata.py` itself is tag-parsing utilities with no DB access); no `organize_music.db` import anywhere in the package; 115 lines; both functions typed (`:33`, `:54`) | match |
| Edge case: "fpcalc times out → (None, None)" | `:97-98` (`TimeoutExpired`); `test:168-176` (fake `sleep 5`, timeout monkeypatched to 0.5 s) | match |
| Edge case: "Empty/malformed JSON → (None, None)" | `:106-111`; `test:158-165` (not JSON), `:192-199` (JSON array) | match |
| "Produces: (fingerprint: str \| None, duration: float \| None), consumed by the hash job's fingerprint step (hpg.5)" | `:56` return annotation; `:115` returns `(raw, _duration(...))` with the base64 string and seconds-as-float | match |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in hpg.3 (hpg: Chromaprint/fpcalc) and
   compare `fingerprinter.py` line by line.** [x] Done: all of the module
   (115 lines) read at the merge state; the mapping table above covers
   approach item 10, invariants item 11, edge cases item 12 and
   produces item 13 sentence for sentence. No rewrite needed.

2. **`fingerprint(path, ext, fpcalc_path)` returns the parsed
   `(fingerprint, duration)` and `(None, None)` when fpcalc is missing,
   exits non-zero, on malformed JSON, and for a non-audio extension
   (without invoking fpcalc).** [x] Success: `test_fingerprint_parses_fpcalc_json`
   (`test:102-120`, asserts the pair, uppercase-ext normalisation `:118`
   and the exact `fpcalc --json <file>` invocation `:120`). Failures:
   missing `test:123-126`, non-zero exit `test:129-136`, malformed JSON
   `test:158-165`, non-audio ext `test:139-155` (sentinel proves no
   invocation). All pass in this run.

3. **Never raises for fpcalc absence/failure; a file-read OSError
   propagates; no bare except, no `except: pass`, nothing swallowed.**
   [x] The module contains exactly three `except` clauses, all explicit:
   `subprocess.TimeoutExpired` (`:97`), `FileNotFoundError` (`:99`, the
   which/exec race — documented `:100-102`), `json.JSONDecodeError`
   (`:108`). Each returns the documented `(None, None)`.
   `grep -c "except :"` over the file → 0; no `except Exception: pass`.
   OSError propagation: `:82-86` + tests `test:226-243`.

4. **The subprocess is bounded (a timeout is set) and the module touches
   no DB and reads no tags.** [x] `timeout=_TIMEOUT_S = 300.0`
   (`:30`, passed at `:95`); import list `:16-24` is `json`, `math`,
   `shutil`, `subprocess`, `pathlib` + the `AUDIO_EXTS` frozenset constant
   (`metadata.py:18`) — no `organize_music.db` import, no tag parser call,
   no file content is read by Python (fpcalc reads the file, subprocess
   only).

5. **Tests were written first and cover the failure cases listed in
   hpg.3 (missing tool, non-zero exit, malformed JSON, non-audio ext);
   they fake fpcalc (no real binary required).** [x] PR #167 body pastes
   the RED run (collection error: `No module named
   'organize_music.fingerprint'`); the ll4 commit message states its two
   OSError tests "failed on the branch before the fix". All four required
   cases are present (`test:123`, `:129`, `:158`, `:139`) plus eight more
   (timeout `:168`, documented `meta.duration` shape `:179`, non-dict JSON
   `:192`, empty fingerprint `:202`, duration-absent `:214`, missing-file
   OSError `:226`, unreadable-file OSError `:233`). Every fake is a shell
   script on a temp `PATH` (`_fake_fpcalc` `test:89-95`, `_on_path`
   `test:98-99`).

6. **`fingerprinter.py` is <= 200 lines with a typed signature;
   `__init__.py` re-exports `fingerprint`; no dead code.** [x] 115 lines
   (`wc -l`, this run; limit 200, `AGENTS_LOCAL.md`); both functions typed
   (`:33` `_duration(meta: object) -> float | None`, `:54-56`);
   `__init__.py:9-11` re-exports with `__all__ = ["fingerprint"]`. No dead
   code: `_duration` is called at `:115`; `_TIMEOUT_S` at `:95`; the
   `math` import serves `:49`.

7. **No code path can replace or delete a library file
   (`tests/test_no_unsafe_calls.py` passes) and you searched the diff
   yourself for rename/replace/unlink/remove/rmtree/move.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand search
   of the combined diff `git show 23700a1 5014388` for
   `rename|replace|unlink|remove|rmtree|move`: the only hits are in test
   scratch cleanup — `probe.unlink` (`test:226-228`) and `shutil.rmtree`
   on the fixture's own session-fallback dir (`test:232`); zero
   filesystem-mutation calls in `src/`. The module's only file contact is
   the read-only `path.open("rb")` pre-check (`:85`).

## Quality gate

This run (repo at `origin/main` `d0e9acf` + this review's doc):
`ruff check .` → All checks passed; `ruff format --check .` → 267 files
already formatted; `pytest -q` → **1252 passed, 2 skipped, 5 warnings**
(27.51 s). `pytest -q tests/fingerprint/ tests/test_no_unsafe_calls.py` →
**14 passed, 1 skipped** (the skip is the chmod-0o000 test, root bypasses
file modes; it passed in the PR #167 and ll4 runs as non-root).

## Findings

None. No new issue filed; no safety finding, so nothing blocks
`organize_music-hpg.5`.

## Considered and not filed

- **A binary whose mode is revoked between `shutil.which` and `exec`
  raises `PermissionError`, which is not caught** (only
  `FileNotFoundError` is, `:99`). `which()` only returns paths that passed
  the executable check, so the window is a mode flip in the milliseconds
  between lookup and exec; "absent" degrades as specified, and a
  non-executable fpcalc is arguably a real configuration error the caller
  should see. Not a spec violation.
- **A usable fingerprint without a duration is kept,
  `(fingerprint, None)`** (`test:214-223`): the spec only mandates
  `(None, None)` for exit/parse failure; keeping the fingerprint is the
  caller-friendly choice. Note for hpg.7 (grouping): its duration gate
  must handle a `None` duration.
- **`_duration` also accepts top-level `meta.length`/`meta.duration`
  spellings** (`:45`) that real fpcalc never emits: extra tolerance,
  harmless, documented in the docstring (`:36-38`).
- **Booleans are rejected as durations** (`:47`): `True` would otherwise
  parse as 1.0 s; a defensive detail worth keeping, noted for the record.
