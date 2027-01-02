"""The edit-field form page: ``GET /edit`` (PLAN §9.3 screen 4, P5-4).

Slice 1 of 3 of the edit screen (organize_music-mau, splits organize_music-
mau.12 which timed out): ``GET /edit?snapshot_id=`` renders the edit form for
a selection snapshot — a field ``<select>`` built from
``organize_music.ops.plan_edit.EDITABLE``, a value input, and an "also
re-apply pattern" checkbox checked by default that shows the current pattern
template. The form posts to ``/batches/edit/preview`` (slice 2,
organize_music-mau.19) with a hidden ``snapshot_id``; this route never
mutates. An unknown, unreadable or missing ``snapshot_id`` is refused with the
same 422 ``INVALID_INPUT`` page the rename form gives (organize_music-dnl.14.6);
a missing or schema-less database is the 503 "run the scan first" page.
"""

from __future__ import annotations

import logging
import re
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from organize_music.db import drafts_db, selections
from organize_music.db.connection import open_reader
from organize_music.naming_vocab import DEFAULT_TEMPLATE
from organize_music.ops.plan_edit import EDITABLE

router = APIRouter()

_LOG = logging.getLogger(__name__)

# The guard code for a snapshot the form cannot be shown for (PLAN §8).
_INVALID = "INVALID_INPUT"

# Selection snapshot ids are uuid4 hex strings (organize_music.db.selections).
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def _open(request: Request) -> sqlite3.Connection | None:
    """A read-only connection to library.db for one request (None if unusable).

    Unusable is logged (plan §8): corrupt or unreadable at warning, a missing
    file — the expected fresh state — at info. The handler owns the
    connection (a sqlite connection may only be used from the thread that
    opened it, so the sync route closes it).
    """
    db_path = request.app.state.db_path
    conn: sqlite3.Connection | None = None
    try:
        conn = open_reader(db_path)
        conn.execute("SELECT 1 FROM files LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        if db_path.is_file():
            _LOG.warning("could not open %s: %s", db_path, exc)
        else:
            _LOG.info("library database not present: %s", db_path)
        conn = None
    return conn


def _not_initialised(request: Request) -> HTMLResponse:
    template = request.app.state.templates
    return template.TemplateResponse(request, "not_initialised.html", status_code=503)


def _snapshot_problem(dconn: sqlite3.Connection, snapshot_id: str) -> str | None:
    """The error message for a missing, unreadable or unknown snapshot_id, or None.

    A blank id is required-but-missing; a non-hex id is unreadable; a hex id the
    scratch database holds no rows for is unknown. A snapshot with zero rows is
    refused too — there is nothing to edit.
    """
    if not snapshot_id.strip():
        return "snapshot_id is required: the selection snapshot id is missing"
    if not _HEX_RE.match(snapshot_id.strip()):
        return f"snapshot_id {snapshot_id!r} is unreadable: expected hex digits"
    if not selections.ids(dconn, snapshot_id):
        return f"no selection snapshot {snapshot_id!r}: unknown, or it has no files"
    return None


def _form_page(
    request: Request,
    snapshot_id: str,
    value: str,
    reapply_pattern: bool,
    template: str,
    error: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    """Render edit.html: the form, pre-filled, optionally with an error."""
    context = {
        "snapshot_id": snapshot_id,
        "fields": list(EDITABLE),
        "value": value,
        "reapply_pattern": reapply_pattern,
        "template": template,
        "error": error,
    }
    return request.app.state.templates.TemplateResponse(
        request, "edit.html", context, status_code=status_code
    )


@router.get("/edit")
def edit_form(
    request: Request,
    conn: sqlite3.Connection | None = Depends(_open),
) -> Response:
    """``GET /edit``: the edit form for a selection snapshot.

    ``snapshot_id`` comes from the query string. A missing or schema-less
    database is the 503 "run the scan first" page, never a 500. A blank,
    unreadable or unknown snapshot is refused with 422 ``INVALID_INPUT`` — the
    same error page the rename form gives (no form shown, nothing to edit).
    Otherwise the form renders: a field ``<select>`` built from ``EDITABLE``,
    a value input, and the re-apply-pattern checkbox checked by default
    showing the current pattern template. GET never mutates.
    """
    try:
        if conn is None:
            return _not_initialised(request)
        snapshot_id = request.query_params.get("snapshot_id", "")
        dconn = drafts_db.open_drafts(request.app.state.state_dir / drafts_db.NAME)
        try:
            problem = _snapshot_problem(dconn, snapshot_id)
        finally:
            dconn.close()
        if problem is not None:
            return _form_page(
                request,
                snapshot_id,
                "",
                False,
                DEFAULT_TEMPLATE,
                {"code": _INVALID, "message": problem},
                422,
            )
        return _form_page(request, snapshot_id, "", True, DEFAULT_TEMPLATE)
    finally:
        if conn is not None:
            conn.close()
