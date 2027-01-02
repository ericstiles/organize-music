"""Confirm side of the rename-by-pattern flow (PLAN §6.4/§9.3, P4-6).

``POST /batches/drafts/{draft_id}/confirm`` is the confirm button on
``preview.html`` (rendered by :mod:`~organize_music.web.rename_preview_store`
for the draft it saved). The route is CSRF-checked by the middleware (PLAN
§9.4), requires ``config.mutations_enabled`` (false answers 403
``MUTATIONS_DISABLED``), and answers 404 for a draft the scratch database
does not hold. A draft of kind ``'quarantine'`` (cpc.8) is dispatched to
:mod:`~organize_music.web.quarantine_confirm`, which keeps this module's
reservation-row pattern with the quarantine kind. For a stored rename
draft it confirms it:

1. a reservation row in ``library.db`` ``batches`` (kind ``'rename'``,
   state ``'discarded'``) — the writer connection enforces foreign keys and
   ``jobs.batch_id`` references ``batches(batch_id)``, so the job must
   carry a real integer ``batch_id`` (no ``draft_id`` column, no
   migration);
2. the scratch ``batches`` + ``operations`` rows the batch handler
   (:mod:`~organize_music.ops.batch_handler`) reads by that id, and the
   consumed ``drafts`` row deleted — one transaction,
   :mod:`~organize_music.web.rename_draft_rows`;
3. exactly one ``batch`` job enqueued with that ``batch_id``.

A scratch-write or enqueue failure removes what was written and answers
503. The answer is a 303 redirect to the jobs page, where the new job row
shows its progress; when it runs, the handler adopts the reservation row
as the ``'confirmed'`` batch (organize_music-7wr). Split from
:mod:`~organize_music.web.routes_rename` by the file-size limit.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from organize_music.db import drafts_db
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import utcnow
from organize_music.web import drafts as web_drafts
from organize_music.web import jobs_page, quarantine_confirm, rename_draft_rows

router = APIRouter()

_LOG = logging.getLogger(__name__)

# The mutation gate (PLAN §9.4): the plan §8 code and message.
_DISABLED = "MUTATIONS_DISABLED"
_DISABLED_MESSAGE = "mutations are disabled (config mutations_enabled: false)"
# A scratch-write or enqueue failure: 503, what was written is removed.
_FAILED = ("INTERNAL", "confirming the draft failed; preview the selection again")


def _open_drafts(state_dir: Path) -> sqlite3.Connection:
    """The scratch database with every table, whichever module created it.

    The preview creates the file through :func:`drafts_db.open_drafts`
    (selections, drafts); the mirror tables are created through
    :func:`web_drafts.open_drafts` (batches, operations); every table is an
    idempotent ``CREATE TABLE IF NOT EXISTS``, so both modules opening the
    same file is safe (see ``db/drafts_db.py``). The confirm writes the
    ``batches``/``operations`` rows and deletes the ``drafts`` row, so it
    needs both schemas.
    """
    conn = drafts_db.open_drafts(state_dir / drafts_db.NAME)
    web_drafts.open_drafts(state_dir).close()
    return conn


def _load_draft(dconn: sqlite3.Connection, draft_id: str) -> sqlite3.Row | None:
    """The scratch ``drafts`` row for ``draft_id``, or None when absent."""
    return dconn.execute(
        "SELECT draft_id, kind, request_json, units_json, created_at "
        "FROM drafts WHERE draft_id = ?",
        (draft_id,),
    ).fetchone()


def _units_of(raw: str | None) -> list[dict[str, object]] | None:
    """The draft's units decoded, or None when the ``units_json`` is not a
    list of objects (corrupt data: the draft is refused, not consumed)."""
    try:
        units = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return None
    if not isinstance(units, list):
        return None
    return [unit for unit in units if isinstance(unit, dict)]


def _insert_reservation(
    conn: sqlite3.Connection, description: str, request_json: str, now: str
) -> int:
    """The library.db ``batches`` reservation row; return its ``batch_id``.

    Kind ``'rename'``, state ``'discarded'`` (both allowed by the 0001
    CHECKs): only the target the job's foreign key needs. The handler
    adopts it (state ``'confirmed'``) when it runs (organize_music-7wr).
    """
    cur = conn.execute(
        "INSERT INTO batches (kind, state, description, request_json, created_at) "
        "VALUES (?, 'discarded', ?, ?, ?)",
        (rename_draft_rows.KIND, description, request_json, now),
    )
    return int(cur.lastrowid)


def _clean_up(state: object, conn: sqlite3.Connection, batch_id: int) -> None:
    """Remove what confirm wrote: the scratch rows, then the reservation.

    Both are best-effort (a failure is logged); the scratch write rolled
    back on its own, so this removes at most the reservation plus, after a
    failed enqueue, the committed scratch rows.
    """
    dconn = _open_drafts(state.state_dir)
    try:
        rename_draft_rows.delete_rows(dconn, batch_id)
    except sqlite3.Error as exc:
        _LOG.warning("confirm cleanup: could not delete scratch batch %s: %s", batch_id, exc)
    finally:
        dconn.close()
    try:
        conn.execute("DELETE FROM batches WHERE batch_id = ?", (batch_id,))
        conn.commit()
    except sqlite3.Error as exc:
        _LOG.warning("confirm cleanup: could not delete reservation batch %s: %s", batch_id, exc)


@router.post("/batches/drafts/{draft_id}/confirm")
def confirm(request: Request, draft_id: str) -> Response:
    """``POST /batches/drafts/{draft_id}/confirm``: confirm the draft.

    Guards, in order: ``config.mutations_enabled`` (403, nothing is
    written), the draft's presence in the scratch ``drafts`` table (404),
    the writer connection (503, as the jobs enqueues), and a readable
    ``units_json`` (503, the draft is kept). A ``'quarantine'`` draft
    (cpc.8) is dispatched to
    :mod:`~organize_music.web.quarantine_confirm` right after the 404
    guard. Then the confirm: the
    ``library.db`` reservation row, the scratch rows with that id, the
    consumed ``drafts`` row, the ``batch`` job, and a 303 redirect to the
    jobs page (the full page; ``/jobs/{id}`` is the polled row fragment,
    not a landing page).
    """
    state = request.app.state
    if not state.mutations_enabled:
        return jobs_page.guard(request, 403, _DISABLED, _DISABLED_MESSAGE)
    dconn = drafts_db.open_drafts(state.state_dir / drafts_db.NAME)
    try:
        draft = _load_draft(dconn, draft_id)
        if draft is None:
            return jobs_page.guard(request, 404, jobs_page.NOT_FOUND, f"no draft {draft_id}")
        units = _units_of(draft["units_json"])
        if draft["kind"] == quarantine_confirm.KIND:
            return quarantine_confirm.confirm(request, draft_id, draft, units)
    finally:
        dconn.close()
    if units is None:
        return jobs_page.guard(
            request, 503, _FAILED[0], f"the units of draft {draft_id} are unreadable"
        )
    conn, problem = jobs_page.writer(request)
    if conn is None:
        code, message = problem or jobs_page.NOT_INIT
        return jobs_page.guard(request, 503, code, message)
    try:
        now = utcnow()
        description = rename_draft_rows.description_for(draft["request_json"])
        reservation_id = 0
        try:
            reservation_id = _insert_reservation(
                conn, description, draft["request_json"] or "", now
            )
            dconn = _open_drafts(state.state_dir)
            try:
                rename_draft_rows.write_rows(
                    dconn,
                    batch_id=reservation_id,
                    draft_id=draft_id,
                    description=description,
                    request_json=draft["request_json"] or "",
                    units=units,
                    now=now,
                )
            finally:
                dconn.close()
            JobsRepo(conn, utcnow).enqueue("batch", reservation_id)
        except sqlite3.Error as exc:
            _LOG.warning("confirm %s failed: %s", draft_id, exc)
            if reservation_id:
                _clean_up(state, conn, reservation_id)
            return jobs_page.guard(request, 503, _FAILED[0], _FAILED[1])
    finally:
        conn.close()
    return RedirectResponse("/jobs", status_code=303)
