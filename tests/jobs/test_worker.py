"""Tests for the single job worker (PLAN §6.4, issue organize_music-6tj.4).

The worker claims queued jobs (batch jobs first, via ``JobsRepo``), runs the
handler registered for the job kind, and records the outcome on the job row.
Handlers see :class:`JobContext`: the claimed job, the worker's write
connection, and ``report``/``cancelled``/``should_yield``. Every test drives
``run_once`` directly (no sleeps): one call claims and runs exactly one job.
"""

import sqlite3
import threading
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.connection import open_writer
from organize_music.db.files_repo import FilesRepo
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import JobContext, JobResult, JobWorker
from organize_music.models import FileRecord

NOW = "2026-01-01T00:00:00Z"


class Clock:
    """A fixed clock: the worker records it on every job row it writes."""

    def __call__(self) -> str:
        return NOW


def make_worker(
    tmp_path: Path, handlers: Mapping[str, Callable[[JobContext], JobResult]]
) -> tuple[JobWorker, sqlite3.Connection]:
    """A fresh migrated library.db, a worker over it, and a second write
    connection the test uses for setup (enqueue, cancel) and assertions."""
    path = tmp_path / "library.db"
    conn = open_writer(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return JobWorker(path, handlers, Clock()), conn


def test_run_once_without_jobs_returns_false(tmp_path: Path) -> None:
    worker, _conn = make_worker(tmp_path, {})
    assert worker.run_once() is False


def test_handler_sees_cancelled_after_request_cancel(tmp_path: Path) -> None:
    seen: list[bool] = []

    def handler(ctx: JobContext) -> JobResult:
        seen.append(ctx.cancelled())
        return JobResult(state="succeeded")

    worker, conn = make_worker(tmp_path, {"scan": handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    repo.request_cancel(jid)
    assert worker.run_once() is True
    assert seen == [True]
    job = repo.get(jid)
    assert job is not None and job.state == "succeeded"


def test_report_updates_progress_row(tmp_path: Path) -> None:
    def handler(ctx: JobContext) -> JobResult:
        ctx.report(3, 10)
        ctx.report(10, 10)
        return JobResult(state="succeeded")

    worker, conn = make_worker(tmp_path, {"scan": handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    job = repo.get(jid)
    assert job is not None and (job.progress_done, job.progress_total) == (10, 10)


def test_paused_result_is_requeued(tmp_path: Path) -> None:
    runs = 0

    def handler(ctx: JobContext) -> JobResult:
        nonlocal runs
        runs += 1
        if runs == 1:
            return JobResult(state="paused")
        return JobResult(state="succeeded")

    worker, conn = make_worker(tmp_path, {"scan": handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    assert repo.get(jid).state == "queued"  # paused, then requeued
    assert worker.run_once() is True
    assert repo.get(jid).state == "succeeded"


def test_scan_pauses_while_batch_queued_and_batch_runs_before_scan_resumes(
    tmp_path: Path,
) -> None:
    finished: list[str] = []
    enqueued: list[int] = []

    def scan_handler(ctx: JobContext) -> JobResult:
        if not enqueued:
            # The UI enqueues a batch while this scan is running.
            JobsRepo(ctx.conn, Clock()).enqueue("batch")
            enqueued.append(1)
        if ctx.should_yield():
            return JobResult(state="paused")  # yield; requeued behind the batch
        finished.append("scan")
        return JobResult(state="succeeded")

    def batch_handler(ctx: JobContext) -> JobResult:
        assert not ctx.should_yield()  # a batch never yields to another batch
        finished.append("batch")
        return JobResult(state="succeeded")

    worker, conn = make_worker(tmp_path, {"scan": scan_handler, "batch": batch_handler})
    repo = JobsRepo(conn, Clock())
    scan_id = repo.enqueue("scan")
    assert worker.run_once() is True  # scan starts, the batch lands, it pauses
    assert repo.get(scan_id).state == "queued"
    assert worker.run_once() is True  # batch claimed first, runs to completion
    assert worker.run_once() is True  # scan resumes with no batch queued
    assert worker.run_once() is False
    assert finished == ["batch", "scan"]  # the batch ran before the scan resumed
    assert repo.get(scan_id).state == "succeeded"


def test_raising_handler_fails_job_with_internal_and_worker_keeps_running(
    tmp_path: Path,
) -> None:
    def bad_handler(ctx: JobContext) -> JobResult:
        raise RuntimeError("boom")

    def good_handler(ctx: JobContext) -> JobResult:
        return JobResult(state="succeeded")

    worker, conn = make_worker(tmp_path, {"scan": bad_handler, "hash": good_handler})
    repo = JobsRepo(conn, Clock())
    scan_id = repo.enqueue("scan")  # oldest non-batch id is claimed first
    hash_id = repo.enqueue("hash")
    assert worker.run_once() is True  # the raising handler: job failed
    assert worker.run_once() is True  # the worker kept running
    failed = repo.get(scan_id)
    assert failed is not None and failed.state == "failed"
    assert failed.error_code == "INTERNAL"
    assert failed.error_detail is not None and "boom" in failed.error_detail
    done = repo.get(hash_id)
    assert done is not None and done.state == "succeeded"


def test_unhandled_kind_fails_with_internal(tmp_path: Path) -> None:
    worker, conn = make_worker(tmp_path, {})  # no handler for 'recover'
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("recover")
    assert worker.run_once() is True
    job = repo.get(jid)
    assert job is not None and job.state == "failed"
    assert job.error_code == "INTERNAL"


def test_handler_returning_invalid_state_fails_job_with_internal(tmp_path: Path) -> None:
    def handler(ctx: JobContext) -> JobResult:
        return JobResult(state="bogus")

    worker, conn = make_worker(tmp_path, {"scan": handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    job = repo.get(jid)
    assert job is not None and job.state == "failed"
    assert job.error_code == "INTERNAL"


def test_worker_marks_running_jobs_interrupted_when_it_opens(tmp_path: Path) -> None:
    worker, conn = make_worker(tmp_path, {})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    repo.claim_next()  # a job left running by a crashed server
    assert worker.run_once() is False  # opens the connection; nothing left queued
    assert repo.get(jid).state == "interrupted"


def test_start_and_stop_leave_no_thread_alone(tmp_path: Path) -> None:
    base = threading.active_count()
    worker, _conn = make_worker(tmp_path, {})
    worker.start()
    worker.stop()  # joins the thread
    assert threading.active_count() == base


def test_start_twice_raises(tmp_path: Path) -> None:
    worker, _conn = make_worker(tmp_path, {})
    worker.start()
    with pytest.raises(RuntimeError):
        worker.start()
    worker.stop()


def test_failed_handler_partial_work_rolls_back(tmp_path: Path) -> None:
    """A handler that writes a ``files`` row then raises leaves no durable row.

    ``finish`` commits, so without a rollback the job row commit would also
    commit the handler's uncommitted partial work (PLAN §6.5). A second
    connection must see no row after the failed run.
    """

    def bad_handler(ctx: JobContext) -> JobResult:
        FilesRepo(ctx.conn).insert_scanned(
            FileRecord(path=Path("album/01 Song.mp3"), size=100, mtime_ns=1, ext="mp3"),
            "audio",
            NOW,
        )
        raise RuntimeError("boom")  # partial work left uncommitted on ctx.conn

    worker, conn = make_worker(tmp_path, {"scan": bad_handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    job = repo.get(jid)
    assert job is not None and job.state == "failed"
    assert FilesRepo(conn).count() == 0  # the partial work was rolled back


def test_handler_oserror_reports_io_error(tmp_path: Path) -> None:
    """An ``OSError`` from a handler is reported as ``IO_ERROR`` (PLAN §8)."""

    def bad_handler(ctx: JobContext) -> JobResult:
        raise FileNotFoundError("[Errno 2] No such file or directory: 'x'")

    worker, conn = make_worker(tmp_path, {"scan": bad_handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    job = repo.get(jid)
    assert job is not None and job.state == "failed"
    assert job.error_code == "IO_ERROR"
    assert job.error_detail is not None and "FileNotFoundError" in job.error_detail


def test_handler_generic_exception_reports_internal(tmp_path: Path) -> None:
    """A non-``OSError`` (a programming error) stays ``INTERNAL``."""

    def bad_handler(ctx: JobContext) -> JobResult:
        raise KeyError("missing")

    worker, conn = make_worker(tmp_path, {"scan": bad_handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    job = repo.get(jid)
    assert job is not None and job.state == "failed"
    assert job.error_code == "INTERNAL"
    assert job.error_detail is not None and "KeyError" in job.error_detail


def test_paused_handler_still_checkpoints(tmp_path: Path) -> None:
    """A handler that commits then pauses keeps its checkpointed work.

    Guards the failure-time rollback against leaking into the pause path:
    ``paused`` goes through ``_apply_outcome``, not the except block.
    """

    def handler(ctx: JobContext) -> JobResult:
        FilesRepo(ctx.conn).insert_scanned(
            FileRecord(path=Path("album/02 Song.mp3"), size=200, mtime_ns=2, ext="mp3"),
            "audio",
            NOW,
        )
        ctx.conn.commit()  # checkpoint: the scan commits its progress
        return JobResult(state="paused")

    worker, conn = make_worker(tmp_path, {"scan": handler})
    repo = JobsRepo(conn, Clock())
    jid = repo.enqueue("scan")
    assert worker.run_once() is True
    assert repo.get(jid).state == "queued"  # paused, then requeued
    assert FilesRepo(conn).count() == 1  # the checkpointed row stays visible
