# End-of-phase review: Phase 5 (PARTIAL — requeued)

Status: **PARTIAL, 2027-01-02.** This end-of-phase review (`organize_music-mau.14`,
catalogue P5-END) could not be completed: the Phase 5 edit UI is not built. The
edit pages were split out of `organize_music-mau.12` today (mau.12 closed via
split, no code) into `organize_music-mau.18`, `.19`, `.20`, all still open. The
bead is requeued on those three (deps added 05:55 UTC by the orchestrator note;
see bead notes) and this write-up is the WIP record for the next run.

Review target: `origin/main` at `06fb91e` (branch `bd/organize_music-mau.14`,
clean checkout). Runs and evidence gathered by the 2027-01-02 Hermes run:
ruff check/format, four full `pytest` runs (two on the default basetemp, one
on a large-volume basetemp with `--cov`, one from a detached clone of
`0264531`), the full coverage table, the bead inventory, and the plan sections
below. No production code was changed in this run; this write-up and the
bead records are the only changes.

## Checklist (every item answered, with evidence)

1. **Gate on a clean checkout
   (`ruff check . && ruff format --check . && pytest -q`), coverage >= 80%
   overall and 100% on pure modules.** [partially — see F-1]
   - `ruff check .` → `All checks passed!`; `ruff format --check .` →
     `320 files already formatted`. Both green on `06fb91e`.
   - `pytest -q` (default basetemp, clean checkout): run 1
     `6 failed, 1486 passed, 2 skipped`; run 2 (re-run, same result)
     `6 failed, 1486 passed, 2 skipped`. The six failures are a
     sandbox-environment artifact, not a code regression — root cause in F-1
     (512 MB `/tmp` tmpfs vs the 256 MiB reserve of `fsops/space.py:18`);
     all six pass in isolation and in file-scoped runs, and a run from a
     detached clone of `0264531` (pre-cpc.7/cpc.8) in the same sandbox was
     fully green: `1481 passed, 2 skipped`.
   - Coverage (`pytest -q --cov`, a third run with the test tmp tree on the
     large `/workspace` volume): total **97.27%** (required 80). Pure
     modules all **100%**: `ops/plan_edit.py` (105 stmts),
     `ops/plan_types.py`, `ops/copy_suffix.py`, `ops/plan_quarantine.py`,
     `naming_vocab.py`, `paths.py`, `fsops/space.py`, `fsops/errno_map.py`,
     `fsops/protocol.py`, `ops/states.py`, `ops/step_dispatch.py`,
     `metadata.py`, `models.py`. Below 100% but not pure (per the Phase 4
     review convention): `ops/retag.py` 97% (108-109, 168),
     `ops/recover_retag.py` 96% (106, 109-110), `ops/unit_precheck.py` 93%
     (78-79), `ops/batch_handler.py` 96%, `ops/batch_runner.py` 99% (144),
     `ops/dirs.py` 92%, `web/quarantine_confirm.py` 69% (Phase 9, not a
     Phase 5 module).
   - Verdict on this item: the gate is green on supported hosts (every Phase 5
     PR merged with a green host gate; the pre-cpc clone run was green here),
     but it is **not** green in this sandbox for either tmp placement —
     follow-up `organize_music-4kl` filed with the exact repro and the fix
     scope. The item cannot be ticked until 4kl lands (or the suite is run on
     a supported host).

2. **The phase deliverable in `docs/WEB_UI_PLAN.md` §12 is met,
   demonstrated, and noted here.** [NO — edit UI missing]
   §12 Phase 5 row: "tag writer, retag op and recovery, batch runner, edit
   UI, edit + re-path".
   - **tag writer** — met: `tags/writer.py` (mp3/m4a, keeps the ID3 version;
     PR #202; `tests/tags/` + the P3-3 hash-unchanged-after-write check),
     100% coverage.
   - **retag op and recovery** — met: `ops/retag.py` (copy, tag, park, swap;
     PR #205), `ops/recover_retag.py` (PR #210), crash matrix in
     `tests/ops/test_recover_retag.py` (45 tests); reviews `mau.5`/`mau.7`
     APPROVE (`docs/reviews/organize_music-mau.2.md` covers the writer
     review's scope too).
   - **batch runner** — met: `ops/step_dispatch.py` + `ops/unit_precheck.py`
     + `ops/batch_runner.py` extensions (slices PR #216, #217, #218; review
     `mau.11` APPROVE WITH FINDINGS, `docs/reviews/organize_music-mau.11.md`).
   - **edit + re-path** — met at the planner level: `ops/plan_edit.py`
     (pure; PR #211; review `mau.9` APPROVE) re-applies the pattern to
     organised rows (Q-8) and emits a retag step plus a move step per row;
     `ops/batch_handler.py` accepts `kind='edit'` drafts (PR #218).
   - **edit UI** — **NOT met**: no edit route exists. `src/organize_music/
     web/app.py` registers no `/edit` router; there is no
     `routes_edit.py`/`edit_preview.py`/`edit_confirm.py` and no
     `templates/edit*.html`. The screen is specified in plan §9.3 screen 4
     (field picker, new value, "also re-apply pattern" → preview → Confirm)
     and was to be built by `mau.12` (closed 2027-01-02: "Split after a 2h
     run timed out with no code: see mau.18, .19, .20"). The three slices
     are open.

3. **Every issue in the phase is closed with its done-commands' output
   recorded.** [NO]
   Closed (17), with PR evidence: mau.1 #202, mau.2 #204 (review), mau.3
   #203, mau.4 #205, mau.5 #208 (review), mau.6 #210, mau.7 #212 (review),
   mau.8 #211, mau.9 #213 (review), mau.10 (closed via split into
   mau.15/16/17 — all merged: #216, #217, #218; review mau.11 #221),
   mau.12 (closed via split into mau.18/19/20 — **not merged**).
   Open: mau.18, mau.19, mau.20 (the edit pages). Deferred: mau.13 (Pi
   check — owner note "Pi checks parked by owner; not gating any phase").
   Unparented Phase 5 follow-up: `organize_music-9ix` (P3, torn retag
   recovery coverage gap from the mau.7 review — a coverage gap, not a
   safety bug; does not block the next phase).

4. **Plan drift: anything implemented differently from the plan is either
   fixed or the plan is updated with the reason.** [no drift found]
   §9.3 screen 4 matches the mau.18/19/20 slice specs exactly (field select
   from `EDITABLE`, value, re-apply-pattern checkbox, preview of tag and
   path changes, confirm through the existing batch route); §6.3 (retag:
   copy, tag, park, swap; free-space precondition) and §6.9 (purge folder)
   match `ops/retag.py` and `ops/plan_edit.py`; Q-8 (re-apply the pattern
   only to already-organised files) matches `plan_edit._classify:120-133`.
   No plan text needs updating.

5. **File follow-up issues for anything left; they block the next phase
   only if they affect safety.** [done]
   - `organize_music-4kl` (new, P3, `discovered-from` mau.14): the sandbox
     suite is not order-independent (F-1) — per-test tmp cleanup + a
     case-sensitivity probe for the case-only rename params. Non-safety
     (test-suite hygiene; the §6.3 reserve behavior is owner-verified on
     the Pi); does not block Phase 6.
   - `organize_music-9ix` (existing, P3): torn retag recovery coverage.
     Non-safety per its own text ("a coverage gap, not a safety bug").
   - No safety findings this run.

## Findings

- **F-1 (filed as `organize_music-4kl`, P3, non-safety): the full suite is
  not order-independent inside the 512 MB `/tmp` sandbox.**
  `fsops/space.py:18` reserves 256 MiB (PLAN §6.3); pytest retains every
  test tmp dir for the whole run and the post-run cleanup
  (`pyproject.toml:49-50`) acts only after the run, so a full run
  accumulates ~100 MB on the 512 MB tmpfs and late-running tests measure
  free space below the reserve. Deterministic (two identical runs,
  `6 failed, 1486 passed, 2 skipped`), all six passing in isolation:
  `tests/ops/test_recover_retag.py::test_recover_a_planned_op_reruns_the_retag`
  (state `failed` != `committed`),
  `::test_retag_crash_matrix_settles_under_recover_all` (`count_calls` = 0:
  `run_retag` bails at precheck), `tests/ops/test_unit_precheck.py::
  test_returns_none_when_all_steps_may_run` and
  `::test_returns_code_of_first_failing_step` (`OUT_OF_SPACE` from
  `unit_precheck.precheck_unit:56-58`),
  `tests/web/test_quarantine_confirm.py::test_confirm_then_worker_quarantines_copies`
  and `tests/web/test_rename_flow.py::test_preview_confirm_worker_moves_the_files_and_the_cover`
  (worker batch result `stopped` != `completed`, same root cause).
  Separately, moving the basetemp to the case-insensitive `/workspace`
  virtiofs share makes 3 case-only rename params fail
  (`tests/ops/test_move.py::test_case_only_rename_passes_through_staged`,
  `::test_move_survives_a_crash_at_every_point[a/one.mp3-a/One.mp3]`,
  `tests/ops/test_recover_move.py::test_crash_matrix_extended_with_recovery
  [a/one.mp3-a/One.mp3]` — `rename_noreplace` raises `DestinationExists`
  because the code branches case handling on `sys.platform == "darwin"` at
  `fsops/primitives.py:51,77`, while the virtiofs share is case-insensitive
  under a Linux platform): `3 failed, 1488 passed, 3 skipped`. A detached
  clone of `0264531` in the same sandbox was fully green (`1481 passed,
  2 skipped`) — the failures track tmp placement and the added edit-crash /
  quarantine tests, not a regression in `src/`.

- **Bead-store note (transparency):** this run's first dolt push of the
  claim succeeded, but a concurrent run (claim 05:41 UTC) and the
  orchestrator (05:55 UTC: the three deps + the "ran too early … stop,
  save what you have as a WIP note and leave this bead open" note) landed
  on the shared dolt remote afterwards, and the follow-up's first push
  conflicted (`merge conflicts in issues require operator resolution`).
  Resolved by adopting the remote as the base (the concurrent run's claim
  and the orchestrator's requeue are the authoritative state) and
  re-creating the follow-up bead (it is `organize_music-4kl`; the
  short-lived first id was never pushed).

## What the next run does (after mau.18/19/20 are merged)

1. `bd dolt pull`; re-verify `origin/main`; re-run the gate
   (`ruff check . && ruff format --check . && .venv/bin/pytest -q`) — note
   the sandbox caveat from F-1 (or run with the basetemp on a large volume
   and record both, as this run did).
2. Verify the edit UI end to end (GET `/edit`, POST
   `/batches/edit/preview`, confirm dispatch; the three slice PRs' bodies
   carry their RED/GREEN output) and re-check coverage and the pure-module
   list against item 1 above.
3. Re-tick items 1-3 with the new evidence; items 4-5 above stand
   (re-check for drift only if the slices deviate from §9.3 screen 4).
4. Finish this write-up (Verdict + PR), open the PR from
   `bd/organize_music-mau.14`, record it in the bead notes.
