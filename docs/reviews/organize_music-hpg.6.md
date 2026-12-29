# Review: Fingerprint in the Hash Job (hpg.5)

Paired review of `organize_music-hpg.5` (Fingerprint job: compute
fingerprints in the hash job, no new job kind; PR #190, merged into
`main` as `5290205`). Review target is the code on `origin/main`
(`5290205`) as of 2026-12-29. Files read line by line:
`src/organize_music/scan/hash_job.py` (145 lines; 130 before the
change, retrieved from `5290205^`),
`src/organize_music/scan/fingerprint_step.py` (61 lines, new),
`src/organize_music/config.py` (193 lines), plus context:
`src/organize_music/web/app.py` (180, unchanged),
`src/organize_music/db/migrations/0001_initial.sql` (unchanged),
`0002_fingerprint.sql`, `src/organize_music/fingerprint/fingerprinter.py`
(reviewed by `organize_music-hpg.4`), `tests/scan/test_hash_job.py`,
`tests/test_config.py`, `tests/conftest.py`, and the plan sections
quoted in hpg.5 (WEB_UI_PLAN §6.4 one-writer/job model and preemption;
the hpg epic description: fpcalc absent on the Pi, "the job can skip").

## Verdict

**APPROVE with one minor finding.** The implementation matches the
hpg.5 spec (in scope, approach, invariants, edge cases, produces)
sentence for sentence in its merged state: the fingerprint rides on the
existing `hash` job kind, the audio-hash behaviour is untouched,
fpcalc absence never fails the job, no schema or handler-map change,
tests first. One dead-code finding: `_SELECT_STALE` selects the
`fingerprint` column that no code path reads (filed as
`organize_music-hpg.12`, P3 polish, non-blocking). No safety finding;
nothing blocks the next slice (`organize_music-hpg.7`).

## What the diff does

One commit, six files (PR #190; `git diff --name-only 5290205^..5290205`):

- `scan/hash_job.py` (130 → 145 lines): `_SELECT_STALE` (`:46-56`) gains
  `kind` and `fingerprint` in the projection and an audio-only
  fingerprint-staleness disjunct (`:52-54`); the per-row loop gains the
  fingerprint step call (`:88-91`) after a successful `_store_hash`.
  `_COMMIT_EVERY` (`:40`), the cancel check (`:80-81`), the
  disk-match skip (`:82`, `:92-95`), the commit/report/yield block
  (`:96-100`) and `_store_hash` (`:120-136`) / `_insert_rehashed`
  (`:139-145`) / `_disk_matches_row` (`:106-117`) are byte-identical to
  `5290205^`.
- `scan/fingerprint_step.py` (new, 61 lines): `store_fingerprint(conn,
  row, file_path, fpcalc_path, now) -> bool` (`:25-61`) — calls
  `fingerprint(file_path, row["ext"], fpcalc_path)` (`:52`), returns
  `False` (write nothing) when the value is `None` (`:53-54`), else
  `UPDATE files SET fingerprint, fingerprint_size,
  fingerprint_mtime_ns, updated_at WHERE file_id = ? AND row_version = ?`
  (`:55-60`) with the stamp `(size, mtime_ns)` from the row.
- `config.py`: `fpcalc_path` in `DEFAULTS` (`:40`), `Config` field
  `fpcalc_path: str = "fpcalc"` (`:72`), `load_config` via
  `_as_str("fpcalc_path", ...)` (`:178`).
- `tests/conftest.py`: new session fixture `exec_base` (`:15-40`),
  noexec-tolerant executable temp base for fakes on `PATH`.
- `tests/scan/test_hash_job.py`: four new tests + `_fake_fpcalc`
  (`:51-64`) and a deterministic-absent default in `make_config`
  (`:81-102`); `test_second_hash_run_hashes_nothing` (`:189`) now fakes
  fpcalc so its fixed-point assertion is host-independent.
- `tests/test_config.py`: three new tests (`:229`, `:240`, `:246`).

## Mapping (spec item → code → status)

| Contract item (hpg.5) | Code | Status |
|---|---|---|
| "After computing the audio payload hash … also computes the Chromaprint fingerprint (via fingerprint() from hpg.3) and stores fingerprint/fingerprint_size/fingerprint_mtime_ns under the same CAS" | `hash_job.py:88-91` calls `store_fingerprint` only for `kind == 'audio'` and only after `_store_hash` returned True; `fingerprint_step.py:52` calls the hpg.3 entry point, `:55-60` writes value + `(size, mtime_ns)` stamp under `WHERE file_id = ? AND row_version = ?` — the same CAS predicate `_store_hash` uses (`:130-136`) | match |
| "Extend the stale-row selection so a row whose fingerprint stamp is also stale is selected" | `hash_job.py:52-54`: `OR (kind = 'audio' AND (fingerprint IS NULL OR fingerprint_size IS NULL OR fingerprint_mtime_ns IS NULL OR fingerprint_size <> size OR fingerprint_mtime_ns <> mtime_ns))` — restricted to audio rows, matching the spec's "art never carries one" | match |
| "Add an fpcalc_path config key (default 'fpcalc') threaded into the handler" | `config.py:40, :72, :178`; the handler already receives the whole `Config` (`web/app.py:71` lambda), so `hash_job.py:91` reads `config.fpcalc_path` and `web/app.py` needs no change (the checklist's "except threading config.fpcalc_path" anticipated a change that was unnecessary) | match (better than required) |
| "When fpcalc is absent the fingerprint step is skipped … but the audio hash still happens — the job must NOT fail" | `fingerprinter.py:87-89` (shutil.which → None → `(None, None)`, reviewed in hpg.4); `fingerprint_step.py:53-54` returns False, writes nothing; the loop counts the row in `hashed` and continues; pinned by `test_hash_job_still_hashes_when_fpcalc_absent` (`test:420-437`) asserting state `succeeded`, `audio_hash` set, all three fingerprint columns NULL | match |
| "Art row → fingerprint not computed" | `hash_job.py:90` gate + audio-only SELECT disjunct (`:52`); `test_second_hash_run_hashes_nothing` asserts the art row's fingerprint stays None (`test:199-201`) | match |
| "File vanished/changed since the scan → skipped (as today)" | `_disk_matches_row` (`:106-117`, byte-identical to pre-change) re-stats and returns False on any OSError or size/mtime mismatch; `hash_job.py:92-95` skips; `test_vanished_file_is_skipped` (`test:353`) passes unchanged | match |
| "Keep the CAS: if row_version changed since selection, write nothing for either the hash or the fingerprint" | both UPDATEs carry `AND row_version = ?` with the version seen at selection (`:134`, `fingerprint_step.py:59`); a miss is a no-op UPDATE (rowcount 0). Under the §6.4 one-writer model no concurrent writer of library.db exists while the worker runs, so a hash-CAS hit and a fingerprint-CAS miss cannot diverge in practice; the CAS is the same belt-and-braces as pre-change | match |
| "No new job kind, no jobs-table change" | PR #190 diff touches neither `src/organize_music/db/` nor `web/app.py` (both byte-identical across `5290205^..5290205`); jobs kind CHECK unchanged at `0001_initial.sql:110` (`IN ('scan','hash','batch','recover')`); handler map unchanged at `web/app.py:69-73` | match |
| "hash_job.py is 130 lines — if integrating would push it past 200, split the fingerprint step into a helper" | 145 lines after (≤ 200 and within the growth budget: 15-line growth vs the larger of 10% (13) and 15 lines — exactly at the allowed floor); the helper is 61 lines | match |
| "Tests first: 4 hash-job tests + config default/override (hpg.5 §9)" | all four named tests exist: `test_hash_job_stores_fingerprint_when_fpcalc_present` (`test:395`), `test_hash_job_still_hashes_when_fpcalc_absent` (`test:420`), `test_stale_selection_includes_fingerprint_only_rows` (`test:466`), `test_config_fpcalc_path_default` as `test_fpcalc_path_defaults_to_fpcalc` (`test_config.py:229`) plus file-override (`:240`) and must-be-a-string (`:246`); one extra pinned test `test_second_run_reprocesses_audio_rows_when_fpcalc_absent` (`test:440`); PR #190 body pastes the RED run (14 failed, 29 passed) | match |
| "Produces: fingerprinted rows for hpg.7/hpg.9; the fpcalc_path key" | rows end with `fingerprint` + matching `(fingerprint_size, fingerprint_mtime_ns)` (`test:414-417` asserts stamp equals `(size, mtime_ns)`); `config.fpcalc_path` public field | match |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in hpg.5 (WEB_UI_PLAN §6.4; hpg
   description) and compare `hash_job.py` (and `fingerprint_step.py`)
   line by line.** [x] Done: `hash_job.py` read in full in both states
   (130 pre / 145 post, retrieved `5290205^`); `fingerprint_step.py`
   (61) read in full; WEB_UI_PLAN §6.4 (one writer, preemption,
   cancel-between-files, startup mount gate) and §6.5 (commit every
   200) compared against the unchanged control flow; hpg epic
   description (fpcalc absent on the Pi; "the job can skip") compared
   against the absence path. The mapping table above covers hpg.5
   items 5, 7, 9, 10, 11, 12, 13 sentence for sentence.

2. **Existing audio-hash behaviour, commit cadence (every 200),
   yield-to-batch, cancel, and row_version CAS unchanged; audio-hash
   result for a row identical to before.** [x] `_COMMIT_EVERY = 200`
   (`hash_job.py:40`), cancel check (`:80-81`),
   commit/report/`should_yield` block (`:96-100`), `_disk_matches_row`
   (`:106-117`), `_store_hash` (`:120-136`) and `_insert_rehashed`
   (`:139-145`) are byte-identical to `5290205^` (verified by
   diffing the two versions). `audio_hash()` itself is untouched. For
   every row the pre-change code selected, the digest computation is
   the same function on the same bytes; for rows selected only because
   the fingerprint stamp is stale, the recomputed BLAKE2b digest is
   identical to the stored one, so `_store_hash` writes back the same
   value and `row["audio_hash"] != digest` (`:86`) is False — no
   spurious `rehashed` event (pinned by the unchanged
   `test_content_change_emits_rehashed_event` `test:259` and
   `test_row_version_changed_mid_run_not_overwritten` `test:291`).
   One side effect to note (not a violation): a hash-current,
   fingerprint-stale row now gets `updated_at` bumped by the hash
   UPDATE even though the hash value is unchanged; the row is genuinely
   reprocessed (fingerprint step), and `updated_at` participates in no
   staleness computation.

3. **No new job kind and no jobs-table change; confirm
   `0001_initial.sql` and `web/app.py` handler map unchanged except
   threading `config.fpcalc_path`; the no-DROP test passes.** [x]
   `git diff --name-only 5290205^..5290205` lists exactly six files
   (the three production paths + three test paths); `git diff --quiet
   5290205^ 5290205 -- <path>` reports both `0001_initial.sql` and
   `web/app.py` byte-identical — in fact no `app.py` change was needed
   because the handler lambda already threads the whole `Config`
   (`web/app.py:71`). Jobs kind CHECK at `0001_initial.sql:110` still
   the original four kinds. `pytest -q tests/db/test_migrations.py` →
   **30 passed** this run (includes
   `test_package_has_no_rollback_files_and_no_drop_statements`);
   a grep of `src/organize_music/db/` for DROP TABLE/INDEX/COLUMN/VIEW/
   TRIGGER → 0 hits, no `*rollback*` files.

4. **fpcalc absent → job succeeds, stores audio_hash, leaves
   fingerprint NULL, does NOT fail the job; fake fpcalc present →
   stores both under the same CAS.** [x] Absent:
   `test_hash_job_still_hashes_when_fpcalc_absent` (`test:420`) —
   state `succeeded`, `result == {"hashed": 3, "skipped": 0}`, every
   row `audio_hash` not None and all three fingerprint columns None.
   Present: `test_hash_job_stores_fingerprint_when_fpcalc_present`
   (`test:395`) — every row `audio_hash` set AND
   `fingerprint == FAKE_FINGERPRINT` with
   `fingerprint_size == size`, `fingerprint_mtime_ns == mtime_ns`.
   "Same CAS": both UPDATEs use `WHERE file_id = ? AND row_version = ?`
   with the row_version seen at selection (`hash_job.py:134`,
   `fingerprint_step.py:59`) and the fingerprint step runs only after
   the hash CAS hit (`hash_job.py:84-91`).

5. **Preconditions (path, size, mtime_ns, row_version) checked before
   any write; fingerprint write is bookkeeping (no row_version bump);
   a lost CAS writes nothing.** [x] `_disk_matches_row` (`:106-117`)
   re-stats `root / row["path"]` and requires
   `(st_size, st_mtime_ns) == (row["size"], row["mtime_ns"])` before
   `audio_hash`/`store_fingerprint` run; both UPDATEs carry the
   `row_version` CAS. Neither write sets `row_version` (the action that
   made the stamp stale already bumped it; stated in both docstrings,
   `:125-128` and `fingerprint_step.py:43-45`); a miss is a rowcount-0
   UPDATE. `test_second_hash_run_hashes_nothing` (`test:189`) asserts
   `row_version` equality across a second run for both stamp sets.

6. **Errors explicit with documented codes; no bare except, no
   `except: pass`; vanished/changed file skipped, not an error.** [x]
   The only `except` in the three touched production files is
   `except OSError: return False` inside `_disk_matches_row`
   (`hash_job.py:115-116`) — explicit, documented (skip, never raise;
   the scan is the disk authority); `fingerprint_step.py` contains no
   `try/except` at all (tool failures degrade inside hpg.3's
   `fingerprint()`; file-read `OSError` propagates, mirroring
   `audio_hash` — `hasher.py` documents the same propagation). Job
   failure paths use `ErrorCode.LIBRARY_NOT_MOUNTED` / `INTERNAL`
   (`hash_job.py:63-73`, unchanged). Hand scan of the PR #190 diff for
   `except :` / `except ...: pass` → none. Vanished/changed skip is
   pinned by `test_vanished_file_is_skipped` (`test:353`) unchanged.

7. **Config gained fpcalc_path (default "fpcalc", `_as_str`);
   load_config and the unknown-key check accept it.** [x]
   `config.py:40` (DEFAULTS), `:72` (field, `str`), `:178`
   (`_as_str("fpcalc_path", values["fpcalc_path"])`); the unknown-key
   check is `set(loaded) - set(DEFAULTS)` (`config.py:97-99`), so the
   key is accepted. Pinned by `test_config.py:229` (default +
   `DEFAULTS` entry), `:240` (file override), `:246`
   (non-string → `ConfigError` naming the key) — all pass this run.

8. **Tests written first and cover the hpg.5 failure cases;
   `hash_job.py` (and helper) ≤ 200 lines, typed signatures, no dead
   code.** [x] RED run pasted in the PR #190 body: `14 failed,
   29 passed` before the change. `hash_job.py` 145 lines,
   `fingerprint_step.py` 61 (both ≤ 200); every function in both
   modules has full argument and return annotations (verified by
   AST scan: zero untyped parameters/returns). No dead code with one
   exception, filed: the `fingerprint` column in the `_SELECT_STALE`
   projection (`hash_job.py:47-48`) is never read by any code path
   (zero occurrences of `row["fingerprint"]` under
   `src/organize_music/scan/`) → **`organize_music-hpg.12`** (P3).

9. **No code path can replace or delete a library file
   (`tests/test_no_unsafe_calls.py` passes) and the diff was searched
   for rename/replace/unlink/remove/rmtree/move.** [x]
   `tests/test_no_unsafe_calls.py` → **3 passed** (this run). Hand
   search of every `+` line of `git diff 5290205^..5290205` for
   `rename(|replace(|unlink(|os.remove|shutil.move|rmtree|remove(`:
   the only hits are in the `tests/conftest.py` `exec_base` fixture —
   `probe.unlink` on its own exec-probe script and `shutil.rmtree` on
   the fixture's own session-fallback directory outside the repo
   (test scratch cleanup, not library files). Zero
   filesystem-mutation calls in the production diff; the step's only
   file contact is the read-only `path.open("rb")` pre-check inside
   hpg.3's `fingerprint()` and fpcalc's own read of the file.

## Quality gate

This run (repo at `origin/main` `5290205` + this review's doc):
`.venv/bin/ruff check .` → All checks passed;
`.venv/bin/ruff format --check .` → all files already formatted;
`.venv/bin/pytest -q` → **1259 passed, 2 skipped** (the two
pre-existing environment skips: root user, case-sensitive
filesystem). Targeted: `pytest -q tests/scan/test_hash_job.py
tests/test_config.py tests/test_no_unsafe_calls.py` → **46 passed**;
`pytest -q tests/db/test_migrations.py` → **30 passed**.

## Findings

- **`organize_music-hpg.12` (P3, filed, non-blocking)**: `_SELECT_STALE`
  (`src/organize_music/scan/hash_job.py:46-56`) selects the
  `fingerprint` column in its projection, but no code path reads
  `row["fingerprint"]` (the loop uses `kind`, `audio_hash`,
  `path`, `ext`, `size`, `mtime_ns`, `file_id`, `row_version` only).
  Dead projection column added by PR #190; the checklist item
  "no dead code" is the sole point of the deviation. Trivial
  (one nullable TEXT column per selected row), no behavior impact,
  does not block `organize_music-hpg.7`.

## Considered and not filed

- **Retry-while-absent churn**: while fpcalc is absent (it is not
  installed on the Pi) every hash-job run re-selects and re-hashes all
  audio rows, because the fingerprint stamp stays NULL (pinned by
  `test_second_run_reprocesses_audio_rows_when_fpcalc_absent`,
  `test:440`: `result == {"hashed": 4, "skipped": 0}` on a run whose
  only staleness is the fingerprint). This is the deliberate,
  documented consequence of the spec's stale-selection extension plus
  the no-failure-on-absence rule (PR #190 body: "a later fpcalc
  install is picked up automatically"), the writes are idempotent and
  CAS-guarded, and the hash job is resumable — an operational cost
  (a steady-state full re-hash of the audio library per run) the
  owner can retire by `apt install libchromaprint-tools` on the Pi
  (the hpg epic's own note), or by a future "fingerprint attempted"
  sentinel should the cost ever matter. Spec-compliant; not filed.
- **`updated_at` bumped on hash-current rows during the retry while
  fpcalc is absent**: side effect of the same retry semantics (the
  hash UPDATE runs unconditionally for a selected row). `updated_at`
  feeds no staleness logic; noted for the record.
- **The fingerprint step is not counted in the job result**: the result
  stays `{"hashed", "skipped"}` and a fingerprint-stored row counts as
  `hashed`. hpg.5 forbids changing the hash job's result/progress
  semantics, and the PR body documents the choice; a separate
  fingerprint progress counter is a presentation concern for hpg.9.
- **A file that becomes unreadable between `_disk_matches_row`'s stat
  and the fingerprint's open raises `OSError` and fails the run**:
  identical to the pre-change behaviour for `audio_hash` (same small
  window, same documented propagation), not a new failure class; the
  one-writer model plus the scan's disk authority keep it theoretical.
