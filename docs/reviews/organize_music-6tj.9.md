# Review: Scan job: stat, reconcile, read tags (organize_music-6tj.9)

Paired review of `organize_music-6tj.8` (PR #114, merged as commit `c1f9176`,
`feat(organize_music-6tj.8): real scan job (stat, reconcile, apply, read tags)`),
which added `src/organize_music/scan/scan_job.py` (155 lines) and
`src/organize_music/db/files_scan.py` (134 lines) with their tests
(`tests/scan/test_scan_job.py`, `tests/db/test_files_scan.py`; 653 insertions in
the single-commit PR). Catalogue id P2-6-R.

Reviewer: Hermes unattended run (session
`local-7df610a34c11506c30d35b364addb4161aae7595a61eb6fcbd0fc04c131073c0`,
**model qwen3.8-27** — not the `model:opus-5.5` the issue is labelled for; see
*Discrepancy* below).

## Verdict

**Approve.** No safety findings: the guard tests pass and a hand search of the
653-line diff confirms no code path can replace or delete a library file (the
module performs no disk changes at all — it walks stat-only and reads tags, and
writes only `files`/`events` rows). Three non-safety findings, filed as new
issues:

- **`organize_music-mph`** (P2 bug, `discovered-from: organize_music-6tj.9`;
  `organize_music-8su.7` is now `blocked-by` it): disk entries that share a
  `path_key` (case- or Unicode-variant names in one directory — reachable on
  the Pi's case-sensitive ext4) make run 1 crash with `IntegrityError` and then
  corrupt a row, which oscillates between the two files' data on every
  subsequent scan. This refutes `organize_music-fvk`'s "a real walk cannot
  yield them" premise (fvk only considered byte-identical duplicate paths).
- **`organize_music-4xp`** (P2 bug): the worker's handler-exception path
  commits the handler's partial work (`JobsRepo` commits every write, and the
  except path calls `repo.finish`), off the plan's commit-every-200 durability
  model, and maps every handler exception to `INTERNAL` — PLAN §8 documents
  `IO_ERROR` for "OSError other than below".
- **`organize_music-10g`** (P3 task, blocks `organize_music-cy0`): the open
  review-fix `cy0` prescribes `last_path = <old path>` for
  `moved_externally`, but every existing writer/consumer in the codebase
  implements `last_path = <last written path>`; the owner must adjudicate
  before `cy0` lands so the fix does not create a cross-module inconsistency.

Nothing blocks the next phase (no safety findings, so `organize_music-6tj.19`
stays unblocked); only the hash job is sequenced behind the P2 fix, following
the `organize_music-thv` precedent (a drift-state corruption blocks the
mutation-path consumer).

## Checklist (every item ticked, with evidence)

- **Plan §7 and §6.5 read, code compared line by line.** PLAN §7 rules map onto
  the applied actions exactly: discovered → fresh present row of its kind
  (`files_scan.py:36-37,46-53` via `FilesRepo.insert_scanned`,
  `files_repo.py:76-104`); present/changed row with same size+mtime →
  `unchanged`, a no-op writing no event (`files_scan.py:34-35`); changed →
  status `changed` + size/mtime + `row_version+1` (`:70-76`); vanished
  present/changed row → `missing`, row kept, never removed (`:77-82`);
  reappearing missing row → `returned` (`:83-89`); externally moved row
  re-pathed to present (`:90-105`). One `events` row per action except
  `unchanged` (`:42,111-118`). PLAN §6.5: commit every 200 files
  (`scan_job.py:33,64,69`); the mount check runs before any scan
  (`scan_job.py:40` gates before the walk at `:52`; the shared primitive
  `mount.py:33-35` honours `library_mount_is_mount_point`, so a dev layout is
  never gated — PLAN §6.4 "Startup"). The 6tj.8 spec items: refuse
  `LIBRARY_NOT_MOUNTED` when unmounted (never mark missing while the drive is
  out, `scan_job.py:40-47`); no library configured → `INTERNAL`
  (`:48-50`); stat-only walk skipping un-indexed kinds
  (`_collect_disk_entries`, `:74-84`; `scanner.py:26` stats only,
  `followlinks=False`); `diff` against every `files` row
  (`_all_rows` = `repo.page(0, repo.count())`, `:87-90` — verified
  `FilesRepo.page` (`files_repo.py:117-123`) passes `LIMIT/OFFSET` straight
  through with no clamp, so a 100k-row baseline is complete); tags for
  discovered/changed audio via `pipeline.read_result` +
  `metadata.interpret`, storing the raw JSON and every field + `_src`
  (`:62-63,100-155`; art rows store no tags — the gate is `_is_audio`);
  `paused` on `ctx.should_yield()` (`:64-68`), `cancelled` on
  `ctx.cancelled()` (`:58-59`); handler registration and `POST /jobs/scan`
  deferred to P2-12 (stated in the commit message; the diff touches no web
  code). PLAN §7's moved_externally hash disambiguation ("then by audio hash")
  is deliberately not wired (`diff` is called without `hashes_for`,
  `scan_job.py:54`): hashing is P3-4, and `FileRow.audio_hash` is already in
  place for when it lands.
- **Crash-matrix test (FaultyFs before/after each fs call) + recovery +
  `assert_consistent`, where the module performs disk changes.** N/A for this
  module: it performs no disk changes — `walk_library` stats only
  (`scanner.py:1-61`, "Never opens files, only stats them"), tag reading is
  the read-only boundary (`tag_reader.py:1` "Side-effect boundary … Read-only";
  `mutagen.File` reads), `interpret` is pure, and every write is a
  `files`/`events` row. The FaultyFs crash matrix
  (`tests/ops/test_recover_crash.py` et al.) belongs to mutation-path modules.
  The DB-side crash safety of the scan's writes is covered instead by: SQLite
  transaction semantics (a batch of ≤200 is all-or-nothing), the pause/resume
  test (`test_scan_job.py:198-219`: queued batch → `paused` → re-run →
  `succeeded`, 3 rows, no duplicates), and a rescan-idempotency probe (delete
  a file, scan → `missing` + 1 event, rescan → job `succeeded`, still exactly
  one `missing` event, `row_version` unchanged — `reconcile.py:152-156`
  re-marks only `present`/`changed` rows).
- **No code path can replace or delete a library file.** Verified two ways.
  1. *The guard tests.* `.venv/bin/pytest -q
  tests/test_no_unsafe_calls.py tests/test_no_silent_except.py` →
  `7 passed` (3 unsafe-call greps over all `src/` outside `fsops/`, 4
  no-swallowed-except). 2. *A hand search of the PR #114 diff* (653 added
  lines): a grep for `os.|shutil|.rename(|.replace(|.unlink(|.remove(|rmtree|open(`
  over the added lines matches only three test-local lines
  (`test_scan_job.py:140` `.rename`, `:166` `.unlink`, `:185`
  `monkeypatch` of `os.path.ismount`); the two source files contain zero
  filesystem-call tokens (only `Path()` constructions and SQL).
- **Preconditions (path, size, mtime_ns, row_version) checked before the first
  disk change.** N/A by design for the scan job: it performs no disk changes,
  and the preview-then-confirm precondition vocabulary (`PREVIEW_STALE` /
  `PRECONDITION_FAILED`, PLAN §6.4/§8) belongs to batch confirms, which
  re-check `expect_row_version` (`files_write.py:50-74` guards
  `row_version` + `status='present'` and raises `StaleRow`). The scan job is
  the reconciler itself — invariant I4 (PLAN §6.10: "Every `present` row
  matches the disk, or is flagged — precondition checks (app) and the
  reconciliation scan") — and by definition it must converge the row to the
  observed state; a `StaleRow`-style guard would defeat reconciliation. The
  implicit precondition (the walk and the row snapshot are seconds old, read
  in the same run on the single writer connection, PLAN §6.4 "One writer") is
  the strongest one available: there is no user-visible preview for the scan
  to go stale against.
- **Errors are explicit and use the documented codes; no bare except, no
  `except: pass`, nothing swallowed.** `grep -c except` → `files_scan.py: 1`
  (a docstring word, "per action except ``unchanged``", `:8`),
  `scan_job.py: 0`: neither new file has an `except` clause. Explicit
  `ValueError`s for malformed actions (`files_scan.py:40,49,64,107`);
  documented codes at the handler boundary (`LIBRARY_NOT_MOUNTED` `:44`,
  `INTERNAL` `:50`); the catch-all worker maps unexpected raises to `INTERNAL`
  (`worker.py:165-167`, documented at `worker.py:7-8`). The guard test
  `tests/test_no_silent_except.py` passes. One gap found (filed, not
  swallowed): OSErrors surface as `INTERNAL`, not the documented `IO_ERROR` —
  `organize_music-4xp`.
- **Tests written first, covering the failure cases listed in 6tj.8.** All
  five tests 6tj.8 names to write first are present in
  `tests/scan/test_scan_job.py`: scan populates audio and art rows with tags
  (`:94`), rename on disk → `moved_externally` on the same `file_id` (`:129`),
  delete → `missing` with an event (`:155`), unmounted (monkeypatched
  `ismount` False) → job `failed` `LIBRARY_NOT_MOUNTED`, zero rows
  (`:179`), queued batch → `paused` → resume without duplicate rows
  (`:198`); plus six action-level tests for `apply`
  (`tests/db/test_files_scan.py:55-144`). The PR is a single commit
  (`c1f9176`) so history cannot prove order; the commit message claims
  "written first, red before the implementation", and the 6tj.8 notes record a
  first TIMEOUT run with all four files present as untracked WIP — the same
  evidentiary standard the 6tj.7 review applied. The named failure cases
  (collision with an existing row, precondition, crash) are covered per item 4
  above; the one crash case NOT covered — a colliding-`path_key` pair — is
  filed as `organize_music-mph`.
- **Files ≤ 200 lines, typed signatures, no dead code.** `wc -l`:
  `files_scan.py` 134, `scan_job.py` 155 (both ≤ 200 ✓, far under the 300 hard
  cap; `hermes-file-limit` globs `src/**/*.py`). Every `def` in all four files
  is fully typed. No dead code: every module-level name is used in code or
  tests; `ruff` (unused-import / unreachable checks) is green; branch
  coverage re-run for the record: `files_scan.py` 90% (missing `40,49,64,107`
  — defensive `ValueError`/`None` branches), `scan_job.py` 91% (missing
  `50,59,80,97,110` — the `root is None`, cancel, kind-None, `row.kind`
  fallback and early-return branches), matching the commit message's claim.

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
on `bd/organize_music-6tj.9` (branch created from `origin/main` `c1f9176`,
which includes merged PR #114), run under the project venv:

```
ruff check .          -> All checks passed!
ruff format --check . -> 173 files already formatted
pytest -q             -> 696 passed, 1 skipped, 5 warnings in 7.96s
```

The 1 skip is the known case-sensitive-filesystem test (meant for the Pi's
exFAT/APFS), the same skip the 6tj.5 and 6tj.7 reviews recorded; the 5
warnings are third-party deprecations (starlette/fastapi/httpx,
yoyo-migrations).

## Findings

- **`organize_music-mph`** (filed, P2 bug, `discovered-from:
  organize_music-6tj.9`; `organize_music-8su.7` now `blocked-by` it):
  two files in one directory whose names share a `path_key` (differing only
  by case on ext4, or by Unicode normalisation) break the scan. Probe
  (`/tmp/probe_pair_state.py`, `z_dup/A.mp3` size 100 + `z_dup/a.mp3` size
  250, three scan runs): run 1 → `failed INTERNAL "IntegrityError: UNIQUE
  constraint failed: files.path_key"` on the second `discovered` insert
  (`reconcile.py:119-148` yields two `discovered` actions;
  `0001_initial.sql:30` forbids the second), while the first insert is
  nevertheless committed by the job's own `finish` (see 4xp); run 2 →
  `succeeded`, but pass 1 (`reconcile.py:102-112`) pairs the second file's
  entry with the first file's row and stamps it `changed` with the second
  file's size/mtime, re-reading the second file's tags onto the first file's
  row (`scan_job.py:62-63`); from run 3 the row **oscillates** between the
  two files' data on every scan — perpetual `changed` status, one `changed`
  event and a `row_version` bump per scan, tags alternating. This is the
  consumer-side version of `organize_music-fvk` (one row takes two actions),
  but refutes its "degenerate; a real walk cannot yield them" premise:
  distinct case/normalisation-variant names are exactly what a case-sensitive
  walk yields, and the user's 100k-file Pi library sits on ext4. Non-safety
  (DB rows only; the scan never touches library files), but it corrupts drift
  state, so the hash job (the next drift-state consumer) is sequenced behind
  the fix, as 6tj.8 was sequenced behind `organize_music-thv`. The owner may
  close `fvk` in favour of `mph` (same fix area: dedupe `diff` by
  `path_key`).
- **`organize_music-4xp`** (filed, P2 bug, `discovered-from:
  organize_music-6tj.9`): `worker.py:163-168` catches a handler exception and
  calls `repo.finish(failed, INTERNAL)`; `JobsRepo` commits every write
  (`jobs_repo.py:53`; `finish` commits at `:123`), so the failed job's own
  bookkeeping **commits the handler's uncommitted partial work** (up to the
  next 200-boundary). Probe (248 files + the colliding pair last): after the
  failed run 1 an external read-only connection sees all 249 rows, and
  `worker._conn.in_transaction` is `False` — nothing was left pending, the
  partial batch was committed. The plan's durability model (§6.5, commit
  every 200 files; an unclean stop loses the uncommitted tail) implies
  rollback-to-last-checkpoint on failure, not commit-on-failure; the worker
  docstring (`worker.py:7-8`) promises only "fails the job with INTERNAL".
  For the scan job today this is benign (per-file actions are self-contained
  and resume is idempotent — it behaves like an unplanned checkpoint), but it
  is undocumented and wrong for any future handler that rolls back its own
  units. Second half of the same except block: every exception maps to
  `INTERNAL`, so a walk `FileNotFoundError` (probe:
  `/tmp/probe_oserr.py` → `('failed', 'INTERNAL',
  'FileNotFoundError: [Errno 2] …')`) is reported as an internal error instead
  of the documented `IO_ERROR` (PLAN §8: "OSError other than below", stops the
  batch). Non-safety, non-blocking.
- **`organize_music-10g`** (filed, P3 task, `discovered-from:
  organize_music-6tj.9`; blocks `organize_music-cy0`): `cy0` (the open
  review-fix for this very PR, created 2026-12-22) prescribes that
  `files_scan.py:99`'s `last_path = entry.path` should instead be
  `row.path` "to correctly preserve the history of the move". But the
  codebase convention is the opposite: `files_write.update_path`
  (`files_write.py:59-63`, b8p.14, approved in `docs/reviews/organize_music-b8p.15.md`;
  asserted at `tests/db/test_files_write.py:68`) writes `last_path = new_path`;
  `insert_scanned` sets `last_path = path` (`files_repo.py:87`, pinned at
  `tests/db/test_files_repo.py:52`); the schema comment is "kept after the
  file is gone" (`0001_initial.sql:10`) — it survives `path → NULL`, which
  only makes sense as the last known location; the UI displays
  `row.path or row.last_path` (`templates/files.html:28`,
  `templates/rename_one.html:2,7`, `routes_rename_one.py:69`) as the
  gone-row fallback. And the move history `cy0` wants to keep already exists:
  the `moved_externally` event carries `detail_json["from"] = row.path`
  (`files_scan.py:130-133`, pinned at `tests/db/test_files_scan.py:130`).
  Implementing `cy0` alone would make `moved_externally` rows disagree with
  every other path writer and with the gone-row display. The owner decides
  the semantics; if old-path wins, `files_write` + tests + templates must
  change together with it.

Considered and not filed (no behavior to fix in this phase):

- Rescan of a stably-`missing` file is idempotent (probe: second scan writes
  no event, `row_version` stays 2, job `succeeded`) — `reconcile.py:152-156`
  fires `missing` only for `present`/`changed` rows.
- A *failed* scan's partial commit (see 4xp) is, for the scan specifically,
  indistinguishable from the designed pause checkpoint (§6.4 preemption:
  "checkpoint, return to `paused`") because each per-file action is
  self-contained and resume is idempotent — hence 4xp is P2 for the worker
  contract, not a scan defect.
- `now = utcnow()` is computed once per run (`scan_job.py:56`) and shared by
  every update/event in that run: a long scan's rows and events carry the
  run's start timestamp. `event_id` preserves order; cosmetic, plan-silent.
- `returned` (same size) does not re-read tags — plan-specified (only
  discovered/changed re-read, 6tj.8 spec); a file edited while missing at the
  same size keeps stale tags until the hash job (P3-4) catches it.
- Progress and `result` count `unchanged` actions in `total`
  (`scan_job.py:55,71`): a no-op rescan reports `{"actions": N}` where N
  includes the no-ops. Cosmetic, plan-silent.
- The full §6.5 mounted check (`st_dev` equality of root/`work_dir`/
  quarantine) is not part of the shared primitive (`mount.py` is
  `ismount` + the config flag); the plan assigns it to startup
  (§6.4 "Startup"), which is P2-12+ wiring — the handler registration this
  issue ships is deliberately not wired (`scan_job.py:3` "registered on the
  jobs page, P2-12").
- A dangling symlink is stat-able (`scanner.py:26`, `follow_symlinks=False`)
  and gets indexed by its name, then a `ReadFailure` row; the plan is silent
  on symlinks, nothing is mutated, and the `read_error` makes the state
  visible.
- `last_path` in the scan's own writes is consistent with the codebase
  convention (see 10g for the adjudication of `cy0`'s dissenting
  prescription).

## Discrepancy (operational, noted not blocking)

The issue and its `model:opus-5.5` label expect this review by a stronger
model than the one that actually performed it (this run is **qwen3.8-27**,
`Youssofal/Qwen3.8-27B`). The review is mechanical — a line-by-line
code/plan comparison, live probes of the edge semantics (the colliding
`path_key` chain, the failed-job commit, the OSError mapping, rescan
idempotency), a hand search of the diff, the guard tests, and the quality
gate — so the model choice does not change the technical verdict. The owner
may decide whether to have this paired review re-run by the labelled model;
it does not block the phase.
