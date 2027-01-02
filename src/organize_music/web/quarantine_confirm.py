"""Confirm side of the quarantine flow (QUARANTINE_PLAN C4, cpc.8).

A ``'quarantine'`` draft (the preview page's confirm, dispatched from
:mod:`~organize_music.web.rename_confirm_batch`) is confirmed here:
a ``library.db`` reservation row (kind ``'quarantine'``, state
``'discarded'``), the scratch ``batches`` + ``operations`` rows
(reusing :func:`rename_draft_rows.write_rows`), the ``drafts`` row
deleted, one ``batch`` job enqueued; a write or enqueue failure
removes what was written (503), the answer a 303 to the jobs page.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from organize_music.db import drafts_db
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import utcnow
from organize_music.web import drafts as web_drafts
from organize_music.web import jobs_page, rename_draft_rows

KIND = "quarantine"
_FAILED = ("INTERNAL", "confirming the draft failed; preview the selection again")

_LOG = logging.getLogger(__name__)


def _open_drafts(state_dir: Path) -> sqlite3.Connection:
    """The scratch database with every table (both schemas are idempotent)."""
    conn = drafts_db.open_drafts(state_dir / drafts_db.NAME)
    web_drafts.open_drafts(state_dir).close()
    return conn


def _description(request_json: str | None) -> str:
    """The draft's stored description (cpc.7 puts it in ``request_json``)."""
    try:
        request = json.loads(request_json or "{}")
    except json.JSONDecodeError:
        request = None
    desc = request.get("description") if isinstance(request, dict) else None
    return desc if isinstance(desc, str) and desc.strip() else "quarantine copies"


def _insert_reservation(
    conn: sqlite3.Connection, description: str, request_json: str, now: str
) -> int:
    """The ``library.db`` reservation row (``'discarded'``); return its id."""
    cur = conn.execute(
        "INSERT INTO batches (kind, state, description, request_json, created_at) "
        "VALUES (?, 'discarded', ?, ?, ?)",
        (KIND, description, request_json, now),
    )
    return int(cur.lastrowid)


def _clean_up(state: object, conn: sqlite3.Connection, batch_id: int) -> None:
    """Remove what confirm wrote (best-effort; the scratch write rolls back)."""
    dconn = _open_drafts(state.state_dir)
    try:
        rename_draft_rows.delete_rows(dconn, batch_id)
    except sqlite3.Error as exc:
        _LOG.warning("confirm cleanup: scratch batch %s: %s", batch_id, exc)
    finally:
        dconn.close()
    try:
        conn.execute("DELETE FROM batches WHERE batch_id = ?", (batch_id,))
        conn.commit()
    except sqlite3.Error as exc:
        _LOG.warning("confirm cleanup: reservation batch %s: %s", batch_id, exc)


def confirm(
    request: Request, draft_id: str, draft: sqlite3.Row, units: list[dict[str, object]]
) -> Response:
    """Confirm the stored quarantine draft (dispatched from the shared
    confirm): the reservation row, the scratch rows, the ``drafts`` row,
    the ``batch`` job, a 303 to /jobs (shared guards ran in the dispatcher)."""
    state = request.app.state
    conn, problem = jobs_page.writer(request)
    if conn is None:
        code, message = problem or jobs_page.NOT_INIT
        return jobs_page.guard(request, 503, code, message)
    try:
        now = utcnow()
        description = _description(draft["request_json"])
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
                    kind=KIND,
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
