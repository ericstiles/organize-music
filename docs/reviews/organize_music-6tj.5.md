# Review: Single job worker with preemption and cancel (organize_music-6tj.5)

Paired review of `organize_music-6tj.4` (PR #104, commit `a9e2d81`,
`feat(organize_music-6tj.4): single job worker with preemption and cancel`),
which added `src/organize_music/jobs/__init__.py` and
`src/organize_music/jobs/worker.py` and wired the worker into
`src/organize_music/web/app.py` (lifespan start/stop): one daemon thread that
owns the ONLY write connection (PLAN §6.4 "One writer"), preemption via
`should_yield` ("Preemption"), cancel via `cancelled()`, and startup marking of
jobs left `running` by a crashed server as `interrupted` ("Startup"). Catalogue
id P2-4-R.

Reviewer: Hermes run `local-b9b9f6b2210094dec0dc4ae5b2502c1f976e38eff69c500429422df1b1d2869a`
(**model qwen3.8-27**, not the `model:opus-5.5` the issue is labelled for; see
*Discrepancy* below).

## Verdict

**Approve.** No safety findings. Nothing blocks the next phase. One non-safety
finding, filed as `organize_music-5pc` (P3): the worker's private
`_open_writer` duplicates the PLAN §6.5 writer-pragma block of the shared
`db/connection.py::open_writer`; consolidate it behind a
`check_same_thread: bool = True` parameter.

The review re-read PLAN §6.4 ("Batches, units, and isolation" — "One writer",
"Preemption", "Startup") and §6.5 (durability pragmas) and compared them to the
merged code line by line; it hand-searched the PR #104 diff for every forbidden
filesystem call, ran the project's guard tests, and ran the quality gate on
`origin/main` (the PR is merged).

## Checklist (every item ticked, with evidence)

- **Plan §6.4 read, code compared line by line.** Every element of the spec
  quoted in 6tj.4 is present in `src/organize_music/jobs/worker.py`:
  `JobResult` frozen dataclass with `state`/`result`/`error` (`worker.py:30-36`);
  `JobContext` exposing the job, the worker's write connection, and
  `report` (`worker.py:45-47`), `cancelled` (`worker.py:49-51`, via
  `JobsRepo.is_cancel_requested`), `should_yield` (`worker.py:53-55`: True when
  a batch job is queued and this job is not a batch —
  `db/jobs_repo.py:145-150`), matching "Preemption" exactly;
  `JobWorker.__init__(db_path, handlers, clock, poll_seconds=0.5)`
  (`worker.py:71-84`); `start()` spawns ONE daemon thread that opens the only
  write connection inside the thread (`worker.py:86-93`, `132-147` via
  `_ensure_repo` `worker.py:111-130`); `stop(timeout=10)` signals and joins
  (`worker.py:95-99`); `run_once()` claims and runs one job, returns False when
  none is queued (`worker.py:102-109`); a handler returning `paused` is
  requeued (`worker.py:171-175`); a handler exception fails the job with
  `INTERNAL`, is logged with traceback, and the worker keeps running
  (`worker.py:164-169`); unknown kind fails with `INTERNAL`
  (`worker.py:159-163`); the web wiring starts the worker on app startup and
  stops it on shutdown (`web/app.py:48` via `jobs/__init__.py:18-24`,
  `app.state.job_worker` at `web/app.py:65`). The only deviation from the spec
  sketch: `JobContext` carries a private `repo` (`worker.py:42`) to implement
  the three checks; every planned API is present and behaves as specced.
  `check_same_thread=False` on the worker connection (`worker.py:118`) is a
  deliberate, documented test-enablement choice (the comment at
  `worker.py:115-117`): in production the connection is opened and used inside
  the worker thread, so access stays serialised.

- **Crash-matrix test (FaultyFs before/after each fs call) + recovery +
  assert_consistent, where the module performs disk changes.** N/A for this
  module. The worker performs no filesystem mutations of library files — its
  disk writes are `jobs`-table rows in `library.db`, each committed immediately
  (PLAN §6.5 "a job row is durable as soon as the repository returns",
  `db/jobs_repo.py:1-9`). The FaultyFs crash matrix is the established pattern
  for the mutation engine that performs the §6.2/§6.3 disk transitions
  (`tests/ops/test_recover_crash.py`, `tests/ops/test_move.py`), not for a
  jobs-table writer. The one DB-level crash case this module owns — a job left
  `running` by a crashed server — is covered:
  `tests/jobs/test_worker.py:177-183` enqueues, claims (the crashed server's
  state), then asserts `run_once`'s connection-open marks it `interrupted`
  (`worker.py:127`). A crash between `finish(paused)` and `requeue`
  (`worker.py:171-175`) leaves the job `paused`: a resumable, not stale, state
  (`mark_interrupted_on_startup` converts only `running`), which is correct by
  design since scan/hash checkpoints live in DB state.

- **No code path can replace or delete a library file.** Verified two ways.
  1. *The guard test.* `.venv/bin/pytest -q tests/test_no_unsafe_calls.py`
     passes (3 tests); it greps every `*.py` under `src/organize_music` except
     `fsops/` for `os.rename`/`os.replace`/`os.remove`/`os.unlink`/
     `shutil.move`/`shutil.rmtree`/`Path.rename`/`Path.replace`/`Path.unlink`.
  2. *A hand search of the PR #104 diff* (483 lines) found no filesystem
     calls at all: the only rename/move-family tokens are the
     `routes_rename_one` router import and name (a web route, not the
     filesystem) and one docstring word ("replaces"). The worker uses only
     `sqlite3` — no `rename`, `replace`, `unlink`, `remove`, `rmtree`, `move`,
     or `shutil` anywhere in the added code.

- **Preconditions (path, size, mtime_ns, row_version) checked before the first
  disk change.** N/A for per-file preconditions: the module makes no disk
  changes to library files; that machinery belongs to the mutation engine
  (Phase 4, PLAN §6.1/§6.2). The module's own preconditions — the database file
  exists (`worker.py:114-115`) and the `jobs` table exists
  (`worker.py:121-125`) — are both checked inside `_ensure_repo` before its
  first disk change, `mark_interrupted_on_startup` (`worker.py:127`); either
  failure raises `_WorkerUnavailable` without writing.

- **Errors are explicit and use the documented codes; no bare except, no
  `except: pass`, nothing swallowed.** The PR adds exactly three `except`
  clauses, all explicit: `except _WorkerUnavailable` logged as a warning with
  the reason (`worker.py:136-138`); `except Exception` in `_loop` logged via
  `_LOG.exception` with the worker continuing (`worker.py:143-145`);
  `except Exception as exc` in `_run_job` logged via `_LOG.exception` (full
  traceback) and the job failed with
  `("INTERNAL", "<type>: <message>")` (`worker.py:165-169`). An invalid state
  returned by a handler fails the job with `INTERNAL` naming the bad state
  (`worker.py:177-183`). `INTERNAL` is a documented code:
  `src/organize_music/errors.py:43` (HTTP 500 at `:59`, user-facing message at
  `:87`). No bare `except`, no `except: pass`, nothing swallowed.

- **Tests written first, covering the failure cases listed in 6tj.4.** All
  four listed tests are present in `tests/jobs/test_worker.py`: a handler sees
  `cancelled()` after `request_cancel` (`:48-62`); a scan handler that checks
  `should_yield` returns `paused` when a batch is enqueued, and the batch runs
  before the scan resumes (`:98-128`, asserting `finished == ["batch", "scan"]`
  and requeue ordering); a raising handler marks the job failed and the next
  job still runs (`:131-151`); start/stop leaves no thread alive
  (`:186-191`). Seven further tests cover the remaining failure cases: no
  jobs returns False (`:43`), progress row (`:65`), paused requeue
  (`:79`), unknown kind → `INTERNAL` (`:154`), invalid state → `INTERNAL`
  (`:164`), interrupted-on-startup (`:177`), double start → `RuntimeError`
  (`:194`). 11 tests, all passing (`.venv/bin/pytest -q tests/jobs/` →
  `11 passed`). TDD-ordering caveat: PR #104 is a single commit (`a9e2d81`), so
  history cannot prove tests-first; the 6tj.4 notes record the tests were
  written in the original run (which timed out mid-work) before the
  implementation was resumed and committed.

- **Files <= 200 lines, typed signatures, no dead code.** `wc -l`:
  `worker.py` 196, `jobs/__init__.py` 24, `web/app.py` 117,
  `tests/jobs/test_worker.py` 199 — all <= 200. Every `def` in the changed
  files has a typed signature (inspected all of `worker.py` and
  `jobs/__init__.py`). No dead code: every `__all__` export is used
  (`web/app.py:24` imports `JobWorker`, `app_lifespan`, `utcnow`), and
  `_TERMINAL` (`worker.py:24`), `_LOG`, `_WorkerUnavailable`, `_open_writer`
  are all referenced.

## Quality gate

`ruff check . && ruff format --check . && pytest -q` on
`bd/organize_music-6tj.5` (branch created from `origin/main` `a9e2d81`, which
includes merged PR #104), run under the project venv:

```
ruff check .          -> All checks passed!
ruff format --check . -> 157 files already formatted
pytest -q            -> 625 passed, 1 skipped, 5 warnings in 7.52s
```

The 1 skip is `tests/fsops/test_primitives.py:80`
(`case-sensitive filesystem: 'a.mp3' and 'A.mp3' are distinct names`), skipped
because the sandbox's filesystem is case-sensitive; the test is meant to run on
the Pi's exFAT and on APFS. The 5 warnings are third-party deprecation
warnings (starlette/fastapi/httpx, yoyo-migrations datetime adapter),
unrelated to this review.

## Findings

- **`organize_music-5pc`** (filed, P3 task,
  `discovered-from: organize_music-6tj.5`): `jobs/worker.py::_open_writer`
  (`worker.py:188-196`) re-implements the four §6.5 writer-pragma statements
  (`row_factory`, `journal_mode=WAL`, `synchronous=FULL`,
  `foreign_keys=ON`) that `db/connection.py::open_writer`
  (`connection.py:20-27`) already sets; the only difference is
  `check_same_thread=False` (`worker.py:118`). Consolidate behind
  `open_writer(path, check_same_thread: bool = True)` and delete the private
  copy, so the §6.5 pragma block lives in exactly one place. Non-safety: the
  duplication is behaviour-identical today and touches no library file; it
  does not block the next phase.

Considered and not filed (no behavior to fix in this phase):

- Coexistence of the worker's write connection and the per-request writer
  under `writer_lock` (the tracer's stand-in, documented in the
  `web/app.py` docstring): the plan's final "one writer" state arrives when
  mutation routes enqueue jobs instead of writing per-request (later phase);
  today no handlers are registered, so the worker thread performs no writes
  while requests may.
- `stop()` returns after its join timeout even if a long handler is still
  running; the daemon thread then finishes, closes the connection in its
  `finally`, and a job left `running` becomes `interrupted` at next startup —
  the same crash path the plan already covers.
- `run_once` is documented as a test driver; in production only the worker
  thread calls it, so the "exactly one thread does all writes" invariant
  holds by construction.

## Discrepancy (operational, noted not blocking)

The issue and its `model:opus-5.5` label expect this review by a stronger
model than the one that actually performed it (this run is **qwen3.8-27**).
The review is mechanical — a line-by-line code/plan comparison, a hand search
of the diff, the guard tests, and the quality gate — so the model choice does
not change the technical verdict. The finding is recorded here and in the PR
body so the owner can decide whether to have the Phase 2 reviews re-run by the
labelled model; it is not a code or safety finding and does not block the
phase.
