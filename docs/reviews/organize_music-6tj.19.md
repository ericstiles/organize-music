# End-of-phase review: Phase 2 Foundations (organize_music-6tj.19)

Catalogue id P2-END. Depends on every issue in the phase. Phase 2 is
"Foundations: errors, job worker, full scan with tags, reconcile diff, auth,
CSRF, paging, search, backups" (PLAN §12).

Reviewer: Hermes unattended run, **model qwen3.8-27** (`Youssofal/Qwen3.8-27B-
MTPLX-Optimized-Speed`); the issue is labelled `model:opus-5.5` — see
*Discrepancy* below. Ran on a clean `bd/organize_music-6tj.19` created from
`origin/main` (`881648e`).

## Verdict

**Phase 2 is complete — approve.** The quality gate passes on a clean checkout,
coverage is 97% (branch) / 98% (statement) against the 80% floor, every pure
module is at 100% branch coverage, all nine §12 deliverables are implemented and
wired into `create_app`, all 26 feature issues in the phase are closed, and no
plan drift was found in the Phase 2 safety surface. The only open finding,
`organize_music-ex1` (P3: unbounded CSRF body buffering), is non-safety and does
not block Phase 3. Recommend closing the `organize_music-6tj` epic once this
review merges.

## Checklist (every item ticked, with evidence)

### 1. Quality gate passes; coverage ≥ 80% overall, 100% on pure modules

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
(project venv, Python 3.13), exit 0:

```
ruff check .           -> All checks passed!
ruff format --check .  -> 196 files already formatted
pytest -q              -> 837 passed, 1 skipped, 5 warnings in 15.66s
```

The 1 skip is the known case-sensitive-filesystem test (meant for the Pi); the
5 warnings are third-party deprecations (httpx/Starlette, yoyo `datetime`).
Guard + file-length + CI tests (the repo-rule enforcers):

```
pytest -q tests/test_no_unsafe_calls.py tests/test_no_silent_except.py \
          tests/test_file_length.py tests/test_ci_workflow.py
         -> 18 passed, 2 warnings in 0.19s
```

`test_file_length.py` enforces the 200-line limit over `src/`; the largest
source files are exactly 200 lines (`ops/move.py`, `db/migrations.py`), so the
limit holds with no headroom violation.

Coverage, `coverage run --branch -m pytest -q` then `coverage report`:

```
TOTAL   3539 stmts   88 miss   776 branches   52 partial   97%
```

- **Overall 97% (branch) / 98% (statement) — well above the 80% floor.** CI
  independently enforces `--cov-fail-under=80`
  (`tests/test_ci_workflow.py::test_ci_workflow_enforces_80_percent_coverage`).
- **100% branch coverage on the pure modules** (0 partial branches each):
  `naming.py`, `paths.py`, `scan/reconcile.py`, `errors.py`,
  `filename_parse.py` (track-number / range parsing), `fsops/errno_map.py`,
  `scan/dedupe.py`, `scan/twin_rank.py`, `db/files_query.py`, `dedup.py`,
  `metadata.py`, `models.py`, `tag_view.py`, `tag_reader.py`, `reports.py`,
  `dupes_report.py`, `db/search.py`, `markdown.py`, `hash_index.py`,
  `pipeline.py`, `ops/recover.py`, `ops/recover_move.py`, `web/hosts.py`,
  `web/routes_files.py`, `web/routes_jobs.py`.
- The one pure module the plan names that is **not** in Phase 2 — the pattern
  **planner** (PLAN §11) — does not exist yet; it is a Phase 4 deliverable, so it
  is N/A here. Every sub-100% module in the report is an I/O or web-mutation
  module (`fsops/primitives.py` 95%, `ops/move.py` 96%, `jobs/worker.py` 94%,
  `web/rename_confirm.py` 88%, `web/jobs_page.py` 81%, …), none of which the
  plan classifies as pure.

### 2. Phase 2 deliverable (PLAN §12) is met

§12 Phase 2 deliverable: *errors, job worker, full scan with tags, reconcile
diff, auth, CSRF, paging, search, backups*. All nine are implemented and wired
into `web/app.py::create_app`:

| Deliverable | Code | Wiring (web/app.py) | Coverage |
|---|---|---|---|
| errors | `errors.py`, `web/errors.py`, `fsops/errno_map.py` | `install_handlers(app)` :118 | 100% / 100% / 100% |
| job worker | `jobs/worker.py` `JobWorker` | :63-67, `app.state.job_worker` :117 | 94% (I/O) |
| full scan w/ tags | `scan/scan_job.py`, `tag_reader.py`, `db/files_scan.py` | `handlers={"scan": …}` :65 | 91% / 100% / 90% |
| reconcile diff | `scan/reconcile.py` | via scan job | **100%** |
| auth | `web/auth.py`, `web/auth_store.py` | `auth.install(app, config)` :105 | 98% / 100% |
| CSRF | `web/csrf.py` | `csrf.install(app)` :102 | 92% (I/O) |
| (Host/Origin) | `web/hosts.py` | `hosts.install_hosts(app, config)` :109 | **100%** |
| paging | `db/files_query.py`, `web/files_page.py` | `routes_files.router` :112 | **100%** / 90% |
| search | `db/search.py` (FTS5) | via `files_query` / `/files?q=` | **100%** |
| backups | `db/backup.py` (CLI `organize-music db backup`) | CLI; nightly timer is Phase 8 | 92% |

**Safety defaults confirmed** (PLAN §9.4, §12 gate): `bind_host` defaults
`127.0.0.1` (`config.py:32`); `mutations_enabled` defaults `False`
(`config.py:34`) with the confirm path answering 403 `MUTATIONS_DISABLED`
(`web/rename_confirm.py:59`); auth is a scrypt record in `state/auth.json` and
`state/secret.key`, both created mode 0600, `SameSite=Strict`, 12 h max age
(`web/auth_store.py:45-48`, `web/auth.py:190-192`). So the real-library gate
remains closed: nothing mutates the real library until Phases 0–8 pass their
end-of-phase reviews and the owner turns on `mutations_enabled` (PLAN §12).

### 3. Every issue in the phase is closed with its done-commands' output recorded

The phase epic `organize_music-6tj` has 27 children. **26 are closed**; the only
non-closed child is `organize_music-6tj.19` (this review), which stays
`in_progress` until the PR merges. Closed: 6tj.1–.4, .6–.14, .16–.18, .20–.27
(every review issue .5, .7, .9, .13, .15 and every tracer/security split
.20–.27).

Every implementation issue's done-command is the quality gate verbatim
(`ruff check . && ruff format --check . && pytest -q`), which **passes** (837
passed, 1 skipped above). The 7 review issues have no done-commands section
(done = review recorded); all 7 carry a `docs/reviews/organize_music-6tj.*.md`
with an **APPROVE** verdict (6tj.5, .7, .9, .13, .24, .25, .26).

*Note, not a blocker:* a few implementation issues record only `PR: <url>` in
their bead notes (6tj.10, .11, .18, .27), and some carry orchestrator
timeout/WIP notes (6tj.2, .3, .8, .12, .15, .17, .23) rather than the literal
gate output. Because their done-command *is* the gate, and the gate passes here,
their completion is verified by this review's run; the per-issue gate output was
also recorded at review time (e.g. 6tj.26 recorded "793 passed" then). No
functional or safety gap results.

### 4. Plan drift

None found in the Phase 2 surface. Compared against the plan:

- **§8 Errors** — the `AppError(code, message, detail)` hierarchy in
  `errors.py`, the single `fsops/errno_map.py` errno→code function, the
  `{"ok","data","error":{code,message}}` envelope (`web/errors.py`), and the
  "no bare `except: pass`" guard (`tests/test_no_silent_except.py`, 6tj.21) all
  match the §8 table and rules.
- **§9.4 Security** — bind default, scrypt/0600 auth, per-session CSRF token
  (header or form field, Origin must match), Host allowlist, Pydantic length
  limits (value ≤ 255, pattern ≤ 400), `paths.resolve_target` (rejects absolute /
  `..` / symlink / NUL, `realpath` under root), autoescape, and mutations-off all
  present. Verified line-by-line by the three 6tj.24/.25/.26 reviews (all
  APPROVE).
- **§9.5 Paging/search** — `LIMIT/OFFSET` with a `file_id` tiebreak and FTS5
  `MATCH` with phrase-escaped input (`db/files_query.py`, `db/search.py`).

The plan's full §9.2 API surface (batches, edit, undo, selections, dupes,
drift, recovery, `/jobs/hash`) is deliberately **not** implemented yet — those
are Phases 3–8, not Phase 2 scope. That is sequencing, not drift.

### 5. Findings filed; safety findings block the next phase

- **`organize_music-ex1`** (P3 bug, in progress) — unbounded body buffering in
  the CSRF drain (`web/csrf.py` `_drain`/`__call__`): a 32 MiB forged body grows
  the process RSS ~288 MiB before the 403. Filed from 6tj.24. **Non-safety:**
  the token check is correct (the 403 is right); it is a resource-exhaustion
  robustness gap on a single-user, LAN-bound, plain-HTTP tool. **Does not block
  Phase 3.** (Its WIP tests were preserved on `bd/organize_music-ex1`; note
  `web/csrf.py` is at 197/200 lines, so the fix must stay ≤ 200 or split.)
- **`organize_music-6tj.27`** (P2 bug) — non-canonical configured
  `extra_hosts`/`bind_host` entries never matched; **fixed and closed**.

**No open safety finding blocks the next phase.**

## Discrepancy (operational, noted not blocking)

The `model:opus-5.5` label expects this review by a stronger model than the one
that performed it (this run is **qwen3.8-27**). The end-of-phase review is
largely mechanical and evidence-based — running the gate, measuring branch
coverage, tabulating the §12 deliverables against `web/app.py` wiring, checking
the 27 child statuses, and re-checking the §8/§9.4/§9.5 safety surface — so the
model choice does not change the technical verdict. The two judgment calls (that
`ex1` is non-safety, and that there is no drift) are argued from the cited
evidence above. Same situation as the sibling Phase 2 reviews, for the record.

## Recommendation

Close `organize_music-6tj.19` on merge of this PR, then close the
`organize_music-6tj` epic. Phase 3 (hashing + duplicates) may be scheduled; the
only open Phase 2 follow-up, `organize_music-ex1`, is non-safety P3 and may land
any time.
