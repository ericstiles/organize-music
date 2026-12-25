# End-of-phase review: Phase 3 Hashing + duplicates (organize_music-8su.10)

Catalogue id P3-END. Depends on every issue in the phase. Phase 3 is
"audio-payload hash (`8su`), hash job, duplicates page" (PLAN §12).

Reviewer: Hermes unattended run, **model qwen3.8-27** (`Youssofal/Qwen3.8-27B-
MTPLX-Optimized-Speed`); the issue is labelled `model:opus-5.5` — see
*Discrepancy* below. Ran on a clean `bd/organize_music-8su.10` created from
`origin/main` (`abddc35`).

## Verdict

**Phase 3 is complete — approve.** The quality gate passes on a clean checkout,
coverage is 97% (branch) / 97% (statement) against the 80% floor, every pure
module is at 100% branch coverage, all three §12 deliverables are implemented,
wired and demonstrated end to end (live demo in *Demonstration*), all nine
issues in the phase are closed, and no plan drift was found in the Phase 3
surface. No safety findings; nothing blocks Phase 4. Recommend closing the
`organize_music-8su` epic once this review merges.

## Checklist (every item ticked, with evidence)

### 1. Quality gate passes; coverage ≥ 80% overall, 100% on pure modules

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
(project venv, Python 3.13), exit 0:

```
ruff check .           -> All checks passed!
ruff format --check .  -> 216 files already formatted
pytest -q              -> 917 passed, 1 skipped, 5 warnings in 19.48s
```

The 1 skip is the known case-sensitive-filesystem test
(`tests/fsops/test_primitives.py:80`, meant for the Pi's exFAT); the 5 warnings
are third-party deprecations (httpx/Starlette `testclient`, yoyo `datetime`).
Guard + file-length + CI tests (the repo-rule enforcers):

```
pytest -q tests/test_no_unsafe_calls.py tests/test_no_silent_except.py \
          tests/test_file_length.py tests/test_ci_workflow.py
         -> 18 passed, 2 warnings in 0.19s
```

Coverage, `pytest -q --cov=organize_music --cov-report=term --cov-branch` then
`coverage report --fail-under=80`:

```
TOTAL   3855 stmts   98 miss   854 branches   55 partial   97%
Required test coverage of 80.0% reached. Total coverage: 96.67%
```

- **Overall 97% (branch) / 97% (statement) — well above the 80% floor.** CI
  independently enforces `--cov-fail-under=80`
  (`tests/test_ci_workflow.py::test_ci_workflow_enforces_80_percent_coverage`).
- **100% branch coverage on the pure modules** (0 miss, 0 partial branches
  each): the Phase 2 set is unchanged and still 100%
  (`naming.py`, `paths.py`, `scan/reconcile.py`, `errors.py`,
  `filename_parse.py`, `fsops/errno_map.py`, `scan/dedupe.py`,
  `scan/twin_rank.py`, `db/files_query.py`, `dedup.py`, `metadata.py`,
  `models.py`, `tag_view.py`, `tag_reader.py`, `reports.py`,
  `dupes_report.py`, `db/search.py`, `markdown.py`, `hash_index.py`,
  `pipeline.py`, `ops/recover.py`, `ops/recover_move.py`, `web/hosts.py`,
  `web/routes_files.py`, `web/routes_jobs.py`, plus `ops/mirror.py`,
  `hash_pipeline.py`, `scanner.py`, `scan/stat_scan.py`), and the Phase 3
  additions: **`audiohash/mp3_range.py` 100%** (41 stmts, 12 branches),
  **`audiohash/mp4_ranges.py` 100%** (37 stmts, 18 branches) — the plan's
  "audio range parsing" — and **`db/dupes_query.py` 100%** (pure read-only
  query).
- The one pure module the plan names that is **not** in Phase 3 — the pattern
  **planner** (PLAN §11) — does not exist yet; it is a Phase 4 deliverable, so
  it is N/A here (same as the Phase 2 review). Every sub-100% module in the
  report is a CLI, I/O, job-worker, DB-write, or web-mutation module, none of
  which the plan classifies as pure:
  `audiohash/hasher.py` 97% (read-only I/O; the 1 partial branch is the
  defensive EOF break, `hasher.py:56`, noted in the 8su.6 review),
  `scan/hash_job.py` 94% (I/O), `web/routes_dupes.py` 92% (web route, same
  class as `web/routes_rename_one.py` 91% from Phase 2), `ops/move.py` 96%
  (mutation executor; its 4 uncovered lines are the crash/precondition
  terminal paths, covered by design via the crash matrix, Phase 1), and the
  unchanged Phase 0–2 remainder (`cli_serve.py` 90%, `jobs/worker.py` 94%,
  `web/jobs_page.py` 81%, …).

### 2. Phase 3 deliverable (PLAN §12) is met and demonstrated

§12 Phase 3 deliverable: *audio-payload hash (`8su`), hash job, duplicates
page*. All three are implemented and wired:

| Deliverable | Code | Wiring | Coverage |
|---|---|---|---|
| audio-payload hash | `audiohash/mp3_range.py` (pure), `audiohash/mp4_ranges.py` (pure), `audiohash/hasher.py` (`audio_hash`, BLAKE2b-128) | consumed by the hash job; `web/app.py` registers the handler | **100%** / **100%** / 97% (I/O) |
| hash job | `scan/hash_job.py` `hash_handler` | `web/app.py` `JobWorker(handlers={"scan": …, "hash": …})`; `POST /jobs/hash` (`web/routes_jobs.py:137`) | 94% (I/O) |
| duplicates page | `web/routes_dupes.py`, `db/dupes_query.py`, `templates/dupes.html` | `web/app.py` `app.include_router(routes_dupes.router, …)`; `GET /dupes?page=` (PLAN §9.2) | 92% / **100%** |

PLAN C3 verified in code (line refs on `abddc35`):

- BLAKE2b-128 over the audio payload, streamed in 1 MiB chunks
  (`hasher.py:49`, `:32`); `hash_kind='audio'` for mp3/m4a
  (`hasher.py:29`, `:114`); whole-file `'file'` kind for every other format
  **and** as the `HashRangeError` fallback (`hasher.py:118-120`).
- Validity stamp `(hash_size, hash_mtime_ns)`; a stale or missing stamp selects
  the row for re-hash (`hash_job.py:39-44`), written with a compare-and-set on
  `row_version` (`hash_job.py:115-121`).
- Resumable and preemptible: commit every 200, `should_yield`, cancel honoured
  (`hash_job.py:34`, `:69`, `:81-85`).
- Groups never mix kinds: the `songs` view groups by `(hash_kind, audio_hash)`
  (`db/migrations/0001_initial.sql:37-40`) and `dupes_query` keys on both.
- The C3 retag corruption check (hash the new temp copy, require equality
  before the swap) is the Phase 5 retag deliverable — sequencing, not drift.

**Live demonstration** (scratch script over a throwaway library; it builds
real files from `tests/fixtures/silence.mp3` / `silence.m4a` and runs the
production `hash_handler` over a migrated `library.db`):

```
1) audio_hash() per file:
  songs/a-1.mp3    kind=audio b67b1d4318780914...
  songs/a-2.mp3    kind=audio b67b1d4318780914...   <- same audio, different ID3v2 tags
  songs/unique.mp3 kind=audio 5fdbec85424b76ef...   <- different audio
  songs/m-1.m4a    kind=audio 588ab4eafa475e11...
  songs/m-2.m4a    kind=audio 588ab4eafa475e11...   <- same mdat, modified ftyp box
  art/cover.jpg    kind=file  6b5894cc75e169c2...   <- other format: whole file

2) production hash_handler (the 'hash' job):
  result: state=succeeded result={'hashed': 6, 'skipped': 0}
  -> validity stamp (hash_size, hash_mtime_ns) matches the row's (size, mtime_ns)

3) dupes_query over the hashed rows (what /dupes renders):
  summary: 2 groups, 2 extra copies, 6574 reclaimable bytes
  group kind=audio b67b1d43... copies=2 total=11160 reclaimable=5569 [a-1(5569), a-2(5591)]
  group kind=audio 588ab4ea... copies=2 total=2010  reclaimable=1005 [m-1(1005), m-2(1005)]

4) second hash_handler run (resumable): result={'hashed': 0, 'skipped': 0}
```

Same audio with different tags yields the same digest (C3's core contract),
the job stamps every row and is resumable, and the groups feed the paged
`/dupes` page (20 groups/page, summary header, PLAN §9.3 screen 7). The same
contracts are pinned by the committed tests: `tests/audiohash/` (11 + 12 + 9 +
5 tests, incl. `test_mp3_title_edit_keeps_audio_hash`),
`tests/scan/test_hash_job.py` (8), `tests/db/test_dupes_query.py` (15),
`tests/web/test_dupes_page.py` (10).

### 3. Every issue in the phase is closed with its done-commands' output recorded

The phase epic `organize_music-8su` has 10 children: 9 feature/review issues
plus this review. **All 9 are closed**; the only non-closed child is
`organize_music-8su.10` (this review), which stays `in_progress` until the PR
merges.

| Issue | Title | Close reason |
|---|---|---|
| 8su.1 | Audio hash: mp3 payload range | merged PR #140 |
| 8su.2 | Review: mp3 payload range | merged PR #142 |
| 8su.3 | Audio hash: m4a mdat ranges | merged PR #141 |
| 8su.4 | Review: m4a mdat ranges | merged PR #143 |
| 8su.5 | Audio hasher | merged PR #144 |
| 8su.6 | Review: Audio hasher | merged PR #146 |
| 8su.7 | Hash job | merged PR #148 |
| 8su.8 | Duplicate groups query | merged PR #149 |
| 8su.9 | Duplicates page | merged PR #151 |

Every implementation issue's done-command is the quality gate verbatim
(`ruff check . && ruff format --check . && pytest -q`), which **passes**
(917 passed, 1 skipped above), so their completion is verified by this
review's run; each also records its merge PR in its bead notes. The three
review issues have no done-commands section (done = review recorded); each
carries a `docs/reviews/organize_music-8su.{2,4,6}.md` with an **APPROVE**
verdict and the gate output from its run (e.g. 8su.6 notes: "ruff check . ->
All checks passed; ruff format --check ."). The one follow-up filed from a
Phase 3 review, `organize_music-5gx` (mutagen layout-pinning regression tests
for `mp3_range`, P3 non-blocking), is **closed** (merged PR #150, commit
`bd33c87`).

### 4. Plan drift

None found in the Phase 3 surface. The three paired reviews (8su.2, 8su.4,
8su.6) each compared their module line by line against PLAN C3 and the
catalogue rows P3-1/P3-2/P3-3 — all concluded **no drift** — and the
interpretations they documented (the `len(head) >= 10` guard and the absence
of an ID3v2 version check in `mp3_range.py`; the mdat "data, not box header"
reading in `mp4_ranges.py`; the `HashRangeError` → whole-file fallback) are
the issue specs' own wording and are documented in the code. This review
re-verified C3 against the code as merged (line refs in section 2 above) and
re-ran the contracts live (*Demonstration*): no discrepancy.

The plan's remaining §9.2 surface (batches, edit, undo, selections, drift,
recovery) is deliberately not implemented yet — those are Phases 4–8, not
Phase 3 scope. That is sequencing, not drift.

### 5. Findings filed; safety findings block the next phase

- **`organize_music-5gx`** (P3, filed from 8su.2) — synthetic mp3 builders can
  be wrong together with the reader; fixed by permanent mutagen layout-pinning
  regression tests (`tests/audiohash/test_mutagen_layout.py`). **Closed**
  (PR #150).
- No new findings from this review. **No open safety finding blocks Phase 4.**

*Considered and not filed:* the persistent nav (`templates/base.html:18-21`)
links only `/files` and `/jobs`; `/dupes` (like the rename page) is reachable
by URL but not linked. The plan is silent on navigation, so this is not drift;
noted for the owner.

## Discrepancy (operational, noted not blocking)

The `model:opus-5.5` label expects this review by a stronger model than the one
that performed it (this run is **qwen3.8-27**). The end-of-phase review is
largely mechanical and evidence-based — running the gate, measuring branch
coverage, tabulating the §12 deliverables against the `web/app.py`/`routes_jobs`
wiring, checking the 10 child statuses, re-verifying C3 line by line, and
re-running the contracts live — so the model choice does not change the
technical verdict. The two judgment calls (that there is no drift, and that
the unlinked `/dupes` nav is not a finding) are argued from the cited evidence
above. Same situation as the sibling Phase 2 and Phase 3 reviews, for the
record.

## Recommendation

Close `organize_music-8su.10` on merge of this PR, then close the
`organize_music-8su` epic. Phase 4 (pattern rename + move) may be scheduled;
no Phase 3 follow-up is open.
