"""Confirm side of the rename-by-pattern flow (PLAN §6.4/§9.3, P4-6).

``POST /batches/drafts/{draft_id}/confirm`` is the confirm button on
``preview.html`` (rendered by :mod:`~organize_music.web.rename_preview_store`
for the draft it saved). The route is CSRF-checked by the middleware (PLAN
§9.4), requires ``config.mutations_enabled`` (false answers 403
``MUTATIONS_DISABLED``), answers 404 for a draft the scratch database does
not hold, and then enqueues exactly one ``batch`` job whose row carries the
draft id in the ``jobs`` table's ``batch_id`` column — the batch handler
(:mod:`~organize_music.ops.batch_handler`) reads it back as
``ctx.job.batch_id`` (PLAN §6.4; no ``draft_id`` column, no migration).
The answer is a 303 redirect to the jobs page, where the new job row shows
its progress. The draft row stays in ``drafts.db`` until the handler
consumes it when the job runs. Split from
:mod:`~organize_music.web.routes_rename` by the file-size limit.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from organize_music.db import drafts_db
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import utcnow
from organize_music.web import jobs_page

router = APIRouter()

# The mutation gate (PLAN §9.4): the same code and message as the tracer's
# confirm (web/rename_confirm.py).
_DISABLED = "MUTATIONS_DISABLED"
_DISABLED_MESSAGE = "mutations are disabled (config mutations_enabled: false)"


def _draft_exists(dconn: sqlite3.Connection, draft_id: str) -> bool:
    """True when the scratch database holds the draft row (the preview's)."""
    row = dconn.execute("SELECT 1 FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
    return row is not None


@router.post("/batches/drafts/{draft_id}/confirm")
def confirm(request: Request, draft_id: str) -> Response:
    """``POST /batches/drafts/{draft_id}/confirm``: enqueue the batch job.

    Guards, in order: ``config.mutations_enabled`` (403, nothing is
    enqueued), the draft's presence in the scratch ``drafts`` table (404),
    and the writer connection (503, as the jobs enqueues). Then exactly one
    ``batch`` job is enqueued, carrying the draft id in the job row's
    ``batch_id`` column, and the answer is a 303 redirect to the jobs page
    (the full page; ``/jobs/{id}`` is the polled row fragment, not a
    landing page).
    """
    state = request.app.state
    if not state.mutations_enabled:
        return jobs_page.guard(request, 403, _DISABLED, _DISABLED_MESSAGE)
    dconn = drafts_db.open_drafts(state.state_dir / drafts_db.NAME)
    try:
        if not _draft_exists(dconn, draft_id):
            return jobs_page.guard(request, 404, jobs_page.NOT_FOUND, f"no draft {draft_id}")
    finally:
        dconn.close()
    conn, problem = jobs_page.writer(request)
    if conn is None:
        code, message = problem or jobs_page.NOT_INIT
        return jobs_page.guard(request, 503, code, message)
    try:
        JobsRepo(conn, utcnow).enqueue("batch", draft_id)
    finally:
        conn.close()
    return RedirectResponse("/jobs", status_code=303)
