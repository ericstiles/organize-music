"""Fail a job whose handler raised (PLAN §6.4, §6.5, §8).

``JobsRepo`` commits every write, so ``finish`` would also commit the
handler's uncommitted partial work since its last checkpoint (PLAN §6.5);
the open transaction is therefore rolled back to that checkpoint first.
An ``OSError`` is reported as ``IO_ERROR`` (PLAN §8); any other exception
as ``INTERNAL``.
"""

from __future__ import annotations

import logging
import sqlite3

from organize_music.db.jobs_repo import Job, JobsRepo

__all__ = ["fail_job"]

_LOG = logging.getLogger(__name__)


def fail_job(conn: sqlite3.Connection, repo: JobsRepo, job: Job, exc: Exception) -> None:
    """Fail ``job``: roll back the open transaction, map the error, finish."""
    try:
        conn.rollback()
    except Exception:
        # A rollback that fails (e.g. a full disk) must not mask the failure.
        _LOG.exception("job %d (%s) rollback failed", job.job_id, job.kind)
    code = "IO_ERROR" if isinstance(exc, OSError) else "INTERNAL"
    repo.finish(job.job_id, "failed", error=(code, f"{type(exc).__name__}: {exc}"))
