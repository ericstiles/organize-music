"""The single job worker: one thread owning the only write connection.

Exactly one thread does all writes to ``library.db`` (PLAN §6.4 "One
writer"): this daemon thread owns the single write connection, claims
queued jobs (batch first), runs the registered handler, and records the
outcome. Long jobs yield to batches: a handler that sees a queued batch
returns ``JobResult(state="paused")`` and is requeued behind it. A handler
exception fails the job (rolled back to its last checkpoint; ``IO_ERROR``
for an ``OSError``, else ``INTERNAL``); the worker keeps running.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from organize_music.db.jobs_repo import Job, JobsRepo
from organize_music.jobs.fail import fail_job

__all__ = ["Handler", "JobContext", "JobResult", "JobWorker"]

Handler = Callable[["JobContext"], "JobResult"]

_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobResult:
    """Outcome of one handler run: state, stored result, (code, detail) error."""

    state: str
    result: Mapping[str, object] | None = None
    error: tuple[str, str] | None = None


class JobContext:
    """What a job handler sees: its job, the worker's write connection, and
    the report/cancelled/should_yield checks made between files (PLAN §6.4)."""

    def __init__(self, job: Job, conn: sqlite3.Connection, repo: JobsRepo) -> None:
        self.job, self.conn, self._repo = job, conn, repo

    def report(self, done: int, total: int | None) -> None:
        """Record progress on the job row (committed immediately)."""
        self._repo.progress(self.job.job_id, done, total)

    def cancelled(self) -> bool:
        """Whether cancel has been requested for this job."""
        return self._repo.is_cancel_requested(self.job.job_id)

    def should_yield(self) -> bool:
        """True when a batch job is queued and this job is not a batch."""
        return self.job.kind != "batch" and self._repo.has_queued_batch()


class _WorkerUnavailable(Exception):
    """The worker cannot open the database (missing file or no jobs table)."""


class JobWorker:
    """The single worker thread: claims one queued job and runs its handler.

    ``start`` spawns one daemon thread that opens the only write connection,
    marks jobs left running by a crashed server interrupted, and polls every
    ``poll_seconds``. ``stop`` signals the loop and joins; ``run_once`` runs
    one job (False when none is queued).
    """

    def __init__(
        self,
        db_path: Path,
        handlers: Mapping[str, Handler],
        clock: Callable[[], str],
        poll_seconds: float = 0.5,
    ) -> None:
        self._db_path, self._handlers, self._clock = db_path, handlers, clock
        self._poll_seconds = poll_seconds
        self._conn: sqlite3.Connection | None = None
        self._repo: JobsRepo | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False

    def start(self) -> None:
        """Start the worker's daemon thread; RuntimeError when already on."""
        if self._started:
            raise RuntimeError("job worker already started")
        self._started = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="job-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        """Signal the loop to stop and join the thread (up to ``timeout`` s)."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def run_once(self) -> bool:
        """Claim and run one queued job; return False when none is queued."""
        repo = self._ensure_repo()
        job = repo.claim_next()
        if job is None:
            return False
        self._run_job(repo, job)
        return True

    def _ensure_repo(self) -> JobsRepo:
        """Open the only write connection (once) and build the repository."""
        if self._repo is None:
            if not self._db_path.is_file():
                raise _WorkerUnavailable(f"database file missing: {self._db_path}")
            # check_same_thread=False: tests run run_once from the main thread;
            # at most one thread runs jobs at a time, so access is serialised.
            conn = _open_writer(self._db_path, check_same_thread=False)
            repo = JobsRepo(conn, self._clock)
            has_jobs = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs'"
            ).fetchone()
            if has_jobs is None:
                conn.close()
                raise _WorkerUnavailable(f"database has no jobs table: {self._db_path}")
            # PLAN §6.4 "Startup": jobs left running become interrupted.
            repo.mark_interrupted_on_startup()
            self._conn = conn
            self._repo = repo
        return self._repo

    def _loop(self) -> None:
        """The worker thread: open, poll, run, close."""
        try:
            self._ensure_repo()
        except _WorkerUnavailable as exc:
            _LOG.warning("job worker not starting: %s", exc)
            return
        try:
            while not self._stop_event.is_set():
                try:
                    self.run_once()
                except Exception:  # a step failure must not kill the worker
                    _LOG.exception("job worker step failed; continuing")
                if self._stop_event.wait(self._poll_seconds):
                    break
        finally:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
                self._repo = None

    def _run_job(self, repo: JobsRepo, job: Job) -> None:
        """Run the handler for one claimed job and record the outcome."""
        conn = self._conn
        if conn is None:  # unreachable: run_once opened the connection first
            raise RuntimeError("job worker connection is not open")
        handler = self._handlers.get(job.kind)
        if handler is None:
            _LOG.error("no handler for job kind %r (job %d)", job.kind, job.job_id)
            repo.finish(job.job_id, "failed", error=("INTERNAL", f"unknown job kind: {job.kind!r}"))
            return
        try:
            outcome = handler(JobContext(job, conn, repo))
        except Exception as exc:  # must not stop the worker (PLAN §6.4)
            _LOG.exception("job %d (%s) handler raised", job.job_id, job.kind)
            fail_job(conn, repo, job, exc)  # rollback to the last checkpoint, map, finish
            return
        self._apply_outcome(repo, job, outcome)

    def _apply_outcome(self, repo: JobsRepo, job: Job, outcome: JobResult) -> None:
        if outcome.state == "paused":
            # Yielding to a queued batch (PLAN §6.4): pause, then requeue.
            repo.finish(job.job_id, "paused")
            repo.requeue(job.job_id)
            return
        if outcome.state not in _TERMINAL:
            _LOG.error("job %d handler returned invalid state %r", job.job_id, outcome.state)
            repo.finish(
                job.job_id,
                "failed",
                error=("INTERNAL", f"invalid job state from handler: {outcome.state!r}"),
            )
            return
        repo.finish(job.job_id, outcome.state, result=outcome.result, error=outcome.error)


def _open_writer(path: Path, check_same_thread: bool) -> sqlite3.Connection:
    """library.db for writing: the open_writer pragmas (WAL, FULL, FKs on);
    the worker passes ``check_same_thread=False`` (see ``_ensure_repo``)."""
    conn = sqlite3.connect(path, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn
