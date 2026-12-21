"""Tests for the jobs repository (PLAN §9.2, issue 6tj.3).

``JobsRepo`` is the single writer's typed access to the ``jobs`` table of
library.db: enqueue, claim (batch jobs first), progress, finish, requeue,
cancel, and startup recovery. Every write commits, so a row is durable as
soon as the repository returns.
"""

import sqlite3
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo

NOW = "2026-01-01T00:00:00Z"


class Clock:
    """A controllable clock: returns a fixed UTC string."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> str:
        return self.now


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def make_repo(tmp_path: Path) -> tuple[JobsRepo, sqlite3.Connection]:
    """A fresh migrated library.db and a JobsRepo over its write connection."""
    path = tmp_path / "library.db"
    conn = open_conn(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return JobsRepo(conn, Clock()), conn


def insert_batch(conn: sqlite3.Connection) -> int:
    """One draft batch row so jobs.batch_id's foreign key can point at it."""
    cur = conn.execute(
        "INSERT INTO batches (kind, state, description, request_json, created_at) "
        "VALUES ('rename', 'draft', 'test batch', '{}', ?)",
        (NOW,),
    )
    return int(cur.lastrowid)


@pytest.fixture
def repo(tmp_path: Path) -> JobsRepo:
    return make_repo(tmp_path)[0]


def test_claim_empty_returns_none(repo: JobsRepo) -> None:
    assert repo.claim_next() is None


def test_enqueue_claim_order_prefers_batch_over_older_scan(repo: JobsRepo) -> None:
    scan = repo.enqueue("scan")
    batch = repo.enqueue("batch")
    first = repo.claim_next()
    assert first is not None
    assert first.job_id == batch
    assert first.kind == "batch"
    second = repo.claim_next()
    assert second is not None
    assert second.job_id == scan
    assert repo.claim_next() is None


def test_enqueue_returns_increasing_ids_and_batch_id_round_trips(
    tmp_path: Path,
) -> None:
    repo, conn = make_repo(tmp_path)
    a = repo.enqueue("scan")
    batch_id = insert_batch(conn)
    b = repo.enqueue("batch", batch_id=batch_id)
    assert b > a
    job_a = repo.get(a)
    job_b = repo.get(b)
    assert job_a is not None and job_a.batch_id is None
    assert job_b is not None and job_b.batch_id == batch_id


def test_claim_sets_running_and_started_at(tmp_path: Path) -> None:
    repo, conn = make_repo(tmp_path)
    jid = repo.enqueue("scan")
    job = repo.claim_next()
    assert job is not None and job.state == "running"
    row = conn.execute("SELECT started_at FROM jobs WHERE job_id = ?", (jid,)).fetchone()
    assert row["started_at"] == NOW


def test_finish_invalid_state_raises(repo: JobsRepo) -> None:
    jid = repo.enqueue("hash")
    repo.claim_next()
    with pytest.raises(ValueError):
        repo.finish(jid, "bogus")
    # The rejected finish leaves the job running.
    assert repo.get(jid).state == "running"


def test_finish_records_error_and_result(repo: JobsRepo) -> None:
    jid = repo.enqueue("scan")
    repo.claim_next()
    repo.finish(jid, "failed", error=("IO_ERROR", "disk full"))
    job = repo.get(jid)
    assert job is not None
    assert job.state == "failed"
    assert job.error_code == "IO_ERROR"
    assert job.error_detail == "disk full"
    assert job.result is None

    jid2 = repo.enqueue("batch")
    repo.claim_next()
    repo.finish(jid2, "succeeded", result={"succeeded": 12, "skipped": 3})
    job2 = repo.get(jid2)
    assert job2 is not None
    assert job2.result == {"succeeded": 12, "skipped": 3}
    assert job2.error_code is None


def test_progress_round_trips(repo: JobsRepo) -> None:
    jid = repo.enqueue("scan")
    repo.claim_next()
    repo.progress(jid, 5, 10)
    job = repo.get(jid)
    assert job is not None
    assert (job.progress_done, job.progress_total) == (5, 10)
    repo.progress(jid, 10, 10)
    assert repo.get(jid).progress_done == 10
    repo.progress(jid, 1, None)
    assert repo.get(jid).progress_total is None


def test_requeue_paused_to_queued(repo: JobsRepo) -> None:
    jid = repo.enqueue("scan")
    repo.claim_next()
    repo.finish(jid, "paused")
    assert repo.get(jid).state == "paused"
    repo.requeue(jid)
    assert repo.get(jid).state == "queued"
    claimed = repo.claim_next()
    assert claimed is not None and claimed.job_id == jid and claimed.state == "running"


def test_requeue_rejects_non_paused(repo: JobsRepo) -> None:
    jid = repo.enqueue("scan")
    with pytest.raises(ValueError):
        repo.requeue(jid)  # queued, not paused
    repo.claim_next()
    with pytest.raises(ValueError):
        repo.requeue(jid)  # running, not paused
    assert repo.get(jid).state == "running"
    with pytest.raises(ValueError):
        repo.requeue(999)  # no such job


def test_cancel_flag_round_trips(repo: JobsRepo) -> None:
    jid = repo.enqueue("scan")
    assert repo.is_cancel_requested(jid) is False
    repo.request_cancel(jid)
    assert repo.is_cancel_requested(jid) is True
    job = repo.claim_next()
    assert job is not None and job.cancel_requested is True
    other = repo.enqueue("hash")
    assert repo.is_cancel_requested(other) is False
    assert repo.is_cancel_requested(999) is False  # missing job


def test_has_queued_batch(repo: JobsRepo) -> None:
    assert repo.has_queued_batch() is False
    repo.enqueue("scan")
    assert repo.has_queued_batch() is False
    repo.enqueue("batch")
    assert repo.has_queued_batch() is True
    repo.claim_next()  # claims the queued batch
    assert repo.has_queued_batch() is False


def test_mark_interrupted_on_startup_converts_only_running(repo: JobsRepo) -> None:
    a = repo.enqueue("scan")
    repo.claim_next()  # a running
    repo.enqueue("scan")
    repo.enqueue("hash")
    repo.claim_next()  # b running
    c = repo.claim_next().job_id  # c running
    assert c is not None
    repo.finish(c, "paused")
    d = repo.enqueue("scan")
    repo.claim_next()  # d running
    repo.finish(d, "succeeded")
    count = repo.mark_interrupted_on_startup()
    assert count == 2
    assert repo.get(a).state == "interrupted"
    b = repo.get(a + 1)  # the second scan
    assert b is not None and b.state == "interrupted"
    assert repo.get(c).state == "paused"
    assert repo.get(d).state == "succeeded"
    assert repo.mark_interrupted_on_startup() == 0  # idempotent


def test_get_missing_returns_none(repo: JobsRepo) -> None:
    assert repo.get(999) is None


def test_recent_orders_newest_first(repo: JobsRepo) -> None:
    for kind in ("scan", "hash", "batch"):
        repo.enqueue(kind)
    recent = repo.recent(2)
    assert [j.kind for j in recent] == ["batch", "hash"]
    assert [j.job_id for j in recent] == [3, 2]
    assert len(repo.recent(10)) == 3


def test_job_is_frozen(repo: JobsRepo) -> None:
    jid = repo.enqueue("scan")
    job = repo.get(jid)
    assert job is not None
    with pytest.raises(FrozenInstanceError):
        job.state = "running"  # type: ignore[misc]
