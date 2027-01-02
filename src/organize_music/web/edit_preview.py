"""The edit-field preview: ``POST /batches/edit/preview`` (PLAN §9.3, P5-7).

Slice 2 of 3 of the edit screen (organize_music-mau.19): the owner posts the
slice 1 form (``GET /edit``, organize_music-mau.18) — a field, a new value,
the "also re-apply pattern" checkbox — for a selection snapshot. The route
validates (a failure re-renders the form with 422 ``INVALID_INPUT``), plans
the rows with the pure planner (``ops.plan_edit``), saves the units as a
draft (kind ``'edit'``, never ``library.db``, PLAN §6.4) and renders
``edit_preview.html`` (per unit current→new value, current→new path, a
status badge); the only write is the one scratch draft row. The confirm
form posts to ``/batches/drafts/{draft_id}/confirm`` (slice 3, mau.20).
"""

from __future__ import annotations

import logging
import re
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError

from organize_music.db import drafts_db, selections
from organize_music.db.connection import open_reader
from organize_music.jobs import utcnow
from organize_music.naming_vocab import DEFAULT_TEMPLATE
from organize_music.ops.plan_edit import EDITABLE, plan_edit
from organize_music.ops.plan_types import UNIT_STATUSES
from organize_music.web import edit_draft
from organize_music.web import rename_preview_inputs as inputs

router = APIRouter()

_LOG = logging.getLogger(__name__)

# The guard code for a snapshot or form value the preview cannot be built
# for (PLAN §8).
_INVALID = "INVALID_INPUT"

# Selection snapshot ids are uuid4 hex strings (organize_music.db.selections).
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def _open(request: Request) -> sqlite3.Connection | None:
    """A read-only connection to library.db (None if unusable; logged, plan
    §8): opened in the body, not as a dependency, since a sqlite connection
    may only be used from the thread that opened it (the event loop thread).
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


def _form_page(request: Request, raw: dict[str, str], reapply: bool, message: str) -> Response:
    """Re-render the slice 1 form (edit.html), pre-filled, with a 422 error."""
    context = {
        "snapshot_id": raw["snapshot_id"],
        "fields": list(EDITABLE),
        "value": raw["value"],
        "reapply_pattern": reapply,
        "template": DEFAULT_TEMPLATE,
        "error": {"code": _INVALID, "message": message},
    }
    return request.app.state.templates.TemplateResponse(
        request, "edit.html", context, status_code=422
    )


def _snapshot_problem(dconn: sqlite3.Connection, snapshot_id: str) -> str | None:
    """The error for a blank, unreadable or unknown snapshot_id, or None."""
    if not snapshot_id.strip():
        return "snapshot_id is required: the selection snapshot id is missing"
    if not _HEX_RE.match(snapshot_id.strip()):
        return f"snapshot_id {snapshot_id!r} is unreadable: expected hex digits"
    if not selections.ids(dconn, snapshot_id):
        return f"no selection snapshot {snapshot_id!r}: unknown, or it has no files"
    return None


def _preview_page(
    request: Request,
    draft_id: str,
    description: str,
    display: list[dict[str, object]],
    counts: dict[str, int],
) -> Response:
    """Render ``edit_preview.html`` for the saved draft (PLAN §9.3 screen 4):
    ``display`` holds one entry per planned unit, in input order.
    """
    context = {
        "draft_id": draft_id,
        "description": description,
        "units": display,
        "counts": counts,
    }
    return request.app.state.templates.TemplateResponse(request, "edit_preview.html", context)


@router.post("/batches/edit/preview")
async def edit_preview(request: Request) -> Response:
    """``POST /batches/edit/preview``: validate, plan, save and render.

    The CSRF check runs in the middleware (P2-10); a missing or schema-less
    database is the 503 "run the scan first" page, never a 500. A form,
    snapshot or planner failure re-renders the form with 422
    ``INVALID_INPUT`` (no draft written); otherwise the rows are planned,
    saved as one ``drafts`` row (``library.db`` is never written) and the
    preview is rendered.
    """
    conn = _open(request)
    if conn is None:
        return _not_initialised(request)
    try:
        form = await request.form()
        raw = {k: str(form.get(k, "") or "") for k in ("snapshot_id", "field", "value")}
        reapply = form.get("reapply_pattern") is not None
        try:
            req = edit_draft.EditForm.model_validate(raw)
        except ValidationError:
            return _form_page(request, raw, reapply, "snapshot_id, field and value are required")
        dconn = drafts_db.open_drafts(request.app.state.state_dir / drafts_db.NAME)
        try:
            problem = _snapshot_problem(dconn, req.snapshot_id)
            value: str | int | None = None
            if problem is None:
                try:
                    value = edit_draft.coerce_value(req.field, req.value)
                except ValueError as exc:
                    problem = str(exc)
            if problem is not None:
                return _form_page(request, raw, reapply, problem)
            template = DEFAULT_TEMPLATE if reapply else None
            rows = inputs.load_track_rows(conn, selections.ids(dconn, req.snapshot_id))
            if not rows:
                return _form_page(
                    request,
                    raw,
                    reapply,
                    f"snapshot {req.snapshot_id} has no files in the library: it may have expired",
                )
            state = request.app.state
            multi = inputs.multi_disc_albums(conn)
            taken = edit_draft.taken_keys(
                conn, state.library_root, rows, req.field, value, template, multi
            )
            purge = edit_draft.purge_keys(state.purge_dir)
            try:
                units = plan_edit(rows, req.field, value, template, taken, purge, multi)
            except ValueError as exc:
                return _form_page(request, raw, reapply, str(exc))
            description = edit_draft.edit_description(req.field, value, len(rows))
            draft_id = edit_draft.save_draft(
                dconn,
                description=description,
                request={
                    "snapshot_id": req.snapshot_id,
                    "field": req.field,
                    "value": value,
                    "reapply_pattern": reapply,
                    "template": template,
                },
                units=units,
                preconds={row.file_id: row for row in rows},
                now=utcnow(),
            )
        finally:
            dconn.close()
        display = [
            edit_draft.unit_display(row, unit, req.field)
            for row, unit in zip(rows, units, strict=True)
        ]
        counts = {status: 0 for status in sorted(UNIT_STATUSES)}
        for unit in units:
            counts[unit.status] += 1
        return _preview_page(request, draft_id, description, display, counts)
    finally:
        conn.close()
