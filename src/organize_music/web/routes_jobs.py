"""Jobs page routes: list, poll, cancel, enqueue a scan or a hash (P2-12, P3-4).

``GET /jobs`` renders the 50 most recent jobs, newest first, with a progress
bar; ``GET /jobs/{job_id}`` returns the row fragment alone, the partial htmx
polls every 2 s while the job is not finished (a finished row carries no poll
trigger, so the polling stops). ``POST /jobs/{job_id}/cancel`` sets the job's
cancel flag (the worker checks it between files, PLAN §6.4); ``POST /jobs/scan``
and ``POST /jobs/hash`` enqueue the job of the kind, refused 409 when one is
already queued or running. The connection and guard helpers live in
:mod:`~organize_music.web.jobs_page` (split to stay under the 200-line limit).
Every ``jobs`` write commits, so a row is durable as soon as the repository
returns (PLAN §6.5); the single job worker claims and runs it — ``create_app``
registers the ``scan`` and ``hash`` handlers.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import utcnow
from organize_music.web import jobs_page
from organize_music.web.presentation import envelope

router = APIRouter()

# GET /jobs shows the recent jobs, not a paged history (PLAN §9.2).
_LIMIT = 50

# An enqueue conflict: outside the batch error vocabulary (PLAN §8 guard codes).
_CONFLICT = "JOB_CONFLICT"

# A live job is queued, running or paused; a paused one is requeued (PLAN §6.4).
_LIVE = (
    "SELECT job_id, state FROM jobs WHERE kind = ?"
    " AND state IN ('queued', 'running', 'paused') ORDER BY job_id DESC LIMIT 1"
)


def _active_kind(conn: sqlite3.Connection, kind: str) -> tuple[int, str] | None:
    """The newest live job of ``kind`` as (job_id, state), or None."""
    row = conn.execute(_LIVE, (kind,)).fetchone()
    if row is None:
        return None
    return (int(row["job_id"]), row["state"])


def _enqueue_single(request: Request, kind: str) -> Response:
    """The shared ``POST /jobs/<kind>`` body (the scan and hash enqueues).

    202 with the new job id; 409 ``JOB_CONFLICT`` when a job of the kind is
    already queued, running or paused (PLAN §9.2).
    """
    conn, guard = jobs_page.writer(request)
    if conn is None:
        code, message = guard or jobs_page.NOT_INIT
        return jobs_page.guard(request, 503, code, message)
    try:
        active = _active_kind(conn, kind)
        if active is not None:
            message = f"a {kind} is already {active[1]} (job {active[0]})"
            return jobs_page.guard(request, 409, _CONFLICT, message)
        job_id = JobsRepo(conn, utcnow).enqueue(kind)
        return JSONResponse(envelope(True, data={"job_id": job_id}), status_code=202)
    finally:
        conn.close()


@router.get("/jobs")
def jobs_list(
    request: Request, conn: sqlite3.Connection | None = Depends(jobs_page.reader)
) -> Response:
    """``GET /jobs``: the 50 most recent jobs, newest first (PLAN §9.2)."""
    if conn is None:
        return jobs_page.not_initialised(request)
    jobs = JobsRepo(conn, utcnow).recent(_LIMIT)
    template = request.app.state.templates
    return template.TemplateResponse(request, "jobs.html", {"jobs": jobs})


@router.get("/jobs/{job_id}")
def job_row(
    request: Request,
    job_id: int,
    conn: sqlite3.Connection | None = Depends(jobs_page.reader),
) -> Response:
    """``GET /jobs/{job_id}``: the row fragment alone (the htmx polled
    partial, PLAN §9.2); a finished row carries no poll trigger."""
    if conn is None:
        return jobs_page.not_initialised(request)
    job = JobsRepo(conn, utcnow).get(job_id)
    if job is None:
        return jobs_page.guard(request, 404, jobs_page.NOT_FOUND, f"no job with id {job_id}")
    template = request.app.state.templates
    return template.TemplateResponse(request, "_job_row.html", {"job": job})


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: int) -> Response:
    """``POST /jobs/{job_id}/cancel``: set the job's cancel flag.

    The worker checks the flag between files and stops at the next check
    (PLAN §6.4); the job's state is unchanged until it observes it. The flag
    is inert once the job is finished, so cancel answers 200 with the
    current state in every case (idempotent and race-safe).
    """
    conn, guard = jobs_page.writer(request)
    if conn is None:
        code, message = guard or jobs_page.NOT_INIT
        return jobs_page.guard(request, 503, code, message)
    try:
        repo = JobsRepo(conn, utcnow)
        job = repo.get(job_id)
        if job is None:
            return jobs_page.guard(request, 404, jobs_page.NOT_FOUND, f"no job with id {job_id}")
        repo.request_cancel(job_id)
        job = repo.get(job_id)
        data = {
            "job_id": job.job_id,
            "state": job.state,
            "cancel_requested": job.cancel_requested,
        }
        return JSONResponse(envelope(True, data=data), status_code=200)
    finally:
        conn.close()


@router.post("/jobs/scan")
def enqueue_scan(request: Request) -> Response:
    """``POST /jobs/scan``: enqueue a ``scan`` job (202, 409 on conflict)."""
    return _enqueue_single(request, "scan")


@router.post("/jobs/hash")
def enqueue_hash(request: Request) -> Response:
    """``POST /jobs/hash``: enqueue a ``hash`` job (202, 409 on conflict)."""
    return _enqueue_single(request, "hash")
