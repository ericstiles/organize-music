"""Typed access to the ``jobs`` table of library.db (PLAN §9.2, issue 6tj.3).

Scans, hashes, and batches run as background jobs with progress, cancel, and a
result the UI can revisit. ``JobsRepo`` is the single writer's typed access to
the table: it enqueues jobs, claims the next one for the job worker (batch jobs
first, PLAN §6.4), reports progress, finishes a job with a result or an error,
re-queues a paused job, and marks running jobs interrupted at startup. Unlike
:mod:`organize_music.db.files_repo`, every write commits: a job row is durable
as soon as the repository returns (PLAN §6.5).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

# The states ``finish`` may move a job to; any other value raises ValueError.
_FINISH_STATES = frozenset({"succeeded", "failed", "cancelled", "paused"})

# claim_next ordering: batch jobs first, then the oldest job id.
_CLAIM_ORDER = "kind = 'batch' DESC, job_id"

# The columns Job projects, in dataclass order (so a row maps positionally).
_SELECT = (
    "SELECT job_id, kind, state, batch_id, progress_done, progress_total, "
    "cancel_requested, result_json, error_code, error_detail FROM jobs"
)


@dataclass(frozen=True)
class Job:
    """One row of the ``jobs`` table, as the worker and the UI consume it.

    ``result`` is the decoded ``result_json`` mapping (None when the job
    finished with no result); ``cancel_requested`` mirrors the 0/1 flag.
    """

    job_id: int
    kind: str
    state: str
    batch_id: int | None
    progress_done: int
    progress_total: int | None
    cancel_requested: bool
    result: Mapping[str, object] | None
    error_code: str | None
    error_detail: str | None


class JobsRepo:
    """Typed access to the ``jobs`` table; every write commits."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], str]) -> None:
        self._conn = conn
        self._clock = clock

    def enqueue(self, kind: str, batch_id: int | None = None) -> int:
        """Insert a queued job and return its new ``job_id``."""
        cur = self._conn.execute(
            "INSERT INTO jobs (kind, state, batch_id, created_at) VALUES (?, 'queued', ?, ?)",
            (kind, batch_id, self._clock()),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def claim_next(self) -> Job | None:
        """Claim the oldest queued job (batch jobs first) and return it.

        The job moves to ``running`` with ``started_at`` set. None when no job
        is queued.
        """
        row = self._conn.execute(
            _SELECT + " WHERE state = 'queued' ORDER BY " + _CLAIM_ORDER + " LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        job_id = int(row["job_id"])
        self._conn.execute(
            "UPDATE jobs SET state = 'running', started_at = ? WHERE job_id = ?",
            (self._clock(), job_id),
        )
        self._conn.commit()
        return replace(_to_job(row), state="running")

    def progress(self, job_id: int, done: int, total: int | None) -> None:
        """Record progress for a job; ``total`` may be None when unknown."""
        self._conn.execute(
            "UPDATE jobs SET progress_done = ?, progress_total = ? WHERE job_id = ?",
            (done, total, job_id),
        )
        self._conn.commit()

    def finish(
        self,
        job_id: int,
        state: str,
        result: Mapping[str, object] | None = None,
        error: tuple[str, str] | None = None,
    ) -> None:
        """Move a job to a final or paused state.

        ``state`` must be one of succeeded, failed, cancelled, paused; any
        other value raises ValueError without writing. ``result`` is stored as
        ``result_json``; ``error`` is the (code, detail) pair.
        """
        if state not in _FINISH_STATES:
            raise ValueError(f"invalid job state: {state!r}")
        code, detail = error if error is not None else (None, None)
        self._conn.execute(
            "UPDATE jobs SET state = ?, result_json = ?, error_code = ?, "
            "error_detail = ?, finished_at = ? WHERE job_id = ?",
            (
                state,
                json.dumps(result) if result is not None else None,
                code,
                detail,
                self._clock(),
                job_id,
            ),
        )
        self._conn.commit()

    def requeue(self, job_id: int) -> None:
        """Move a paused job back to queued; ValueError when it is not paused."""
        row = self._conn.execute("SELECT state FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None or row["state"] != "paused":
            raise ValueError(f"job {job_id} is not paused")
        self._conn.execute("UPDATE jobs SET state = 'queued' WHERE job_id = ?", (job_id,))
        self._conn.commit()

    def request_cancel(self, job_id: int) -> None:
        """Set the cancel flag on a job (the worker checks it between files)."""
        self._conn.execute("UPDATE jobs SET cancel_requested = 1 WHERE job_id = ?", (job_id,))
        self._conn.commit()

    def is_cancel_requested(self, job_id: int) -> bool:
        """Whether the cancel flag is set; False for a missing job."""
        row = self._conn.execute(
            "SELECT cancel_requested FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return row is not None and bool(row["cancel_requested"])

    def has_queued_batch(self) -> bool:
        """Whether any batch job is queued (the preemption check, PLAN §6.4)."""
        row = self._conn.execute(
            "SELECT 1 FROM jobs WHERE kind = 'batch' AND state = 'queued' LIMIT 1"
        ).fetchone()
        return row is not None

    def mark_interrupted_on_startup(self) -> int:
        """Mark every running job interrupted; return the number converted."""
        cur = self._conn.execute("UPDATE jobs SET state = 'interrupted' WHERE state = 'running'")
        self._conn.commit()
        return cur.rowcount

    def get(self, job_id: int) -> Job | None:
        """Return the job with ``job_id``, or None when no such job exists."""
        row = self._conn.execute(_SELECT + " WHERE job_id = ?", (job_id,)).fetchone()
        return _to_job(row) if row is not None else None

    def recent(self, limit: int) -> list[Job]:
        """The newest ``limit`` jobs, newest first."""
        rows = self._conn.execute(_SELECT + " ORDER BY job_id DESC LIMIT ?", (limit,)).fetchall()
        return [_to_job(r) for r in rows]


def _to_job(row: sqlite3.Row) -> Job:
    """Map a ``jobs`` row to a :class:`Job` (projected columns, in order)."""
    raw_result = row["result_json"]
    return Job(
        job_id=row["job_id"],
        kind=row["kind"],
        state=row["state"],
        batch_id=row["batch_id"],
        progress_done=row["progress_done"],
        progress_total=row["progress_total"],
        cancel_requested=bool(row["cancel_requested"]),
        result=json.loads(raw_result) if raw_result is not None else None,
        error_code=row["error_code"],
        error_detail=row["error_detail"],
    )
