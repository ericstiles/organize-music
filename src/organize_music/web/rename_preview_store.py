"""The rename-by-pattern preview: the flow, the draft saving and the pages.

Part 3 of 3 of the rename-by-pattern preview page (organize_music-dnl.14.7,
PLAN §9.3 screen 3): :func:`preview_response` takes the route's connections
and parsed fields, resolves the snapshot, assembles the planner inputs (see
:mod:`~organize_music.web.rename_preview_inputs`), calls
:func:`~organize_music.web.rename_preview.build_preview`, saves the units
as one row of the scratch ``drafts`` table (``library.db`` is never
written, PLAN §6.4) and answers ``preview.html`` — or the form with 422.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from fastapi.responses import Response

from organize_music.db import selections
from organize_music.db.files_repo import FileRow
from organize_music.db.track_rows import TrackRow
from organize_music.naming_vocab import PLACEHOLDERS
from organize_music.ops.plan_types import PlannedUnit
from organize_music.web import rename_preview_inputs as inputs
from organize_music.web.rename_preview import Preview, build_preview


def _utcnow() -> str:
    """A UTC timestamp for the draft row."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _unit_values(unit: PlannedUnit, row: FileRow | TrackRow) -> dict[str, object]:
    """One unit's stored values: the plan plus the captured preconditions.

    ``expect_path``/``size``/``mtime``/``row_version`` are the row's values
    at preview time (the confirm job re-checks them at run time).
    """
    return {
        "file_id": unit.file_id,
        "status": unit.status,
        "current": unit.current,
        "proposed": unit.proposed,
        "message": unit.message,
        "steps": [{"kind": step.kind, "params": dict(step.params)} for step in unit.steps],
        "expect_path": row.path,
        "size": row.size,
        "mtime": row.mtime_ns,
        "row_version": row.row_version,
    }


def save_batch_draft(
    conn: sqlite3.Connection,
    *,
    template: str,
    overrides: Mapping[int, str],
    units: Sequence[PlannedUnit],
    preconds: Mapping[int, FileRow | TrackRow],
    now: str,
) -> str:
    """Save the preview's units as one ``drafts`` row; return the draft id.

    ``conn`` is the scratch database: one INSERT with a fresh ``uuid4`` hex
    ``draft_id``, ``kind`` ``'pattern'``, ``request_json`` and ``units_json``.
    """
    draft_id = uuid.uuid4().hex
    units_json = json.dumps([_unit_values(unit, preconds[unit.file_id]) for unit in units])
    request_json = json.dumps(
        {"template": template, "overrides": {str(i): v for i, v in overrides.items()}}
    )
    conn.execute("BEGIN")
    try:
        conn.execute(
            "INSERT INTO drafts (draft_id, kind, request_json, units_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (draft_id, "pattern", request_json, units_json, now),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return draft_id


def build_draft(
    conn: sqlite3.Connection,
    dconn: sqlite3.Connection,
    *,
    root: Path,
    snapshot_id: str,
    template: str,
    overrides: Mapping[int, str],
    now: str,
) -> tuple[str, Preview]:
    """Resolve the snapshot, build the preview and save it as a draft.

    ``conn`` is the read-only ``library.db`` connection; ``dconn`` the
    scratch database. Returns the draft id and the preview.
    """
    ids = selections.ids(dconn, snapshot_id)
    rows = inputs.load_track_rows(conn, ids)
    folders = {inputs.folder_of(row.path) for row in rows if row.path is not None}
    multi = inputs.multi_disc_albums(conn)
    taken = inputs.taken_keys(conn, root, rows, template, overrides, multi)
    arts = inputs.art_rows_for(conn, folders)
    preview = build_preview(
        rows,
        template,
        overrides,
        taken,
        multi,
        arts,
        inputs.folder_audio_counts(conn),
        inputs.identical_for(conn),
    )
    preconds: dict[int, FileRow | TrackRow] = {row.file_id: row for row in rows}
    preconds.update({row.file_id: row for row in arts})
    draft_id = save_batch_draft(
        dconn,
        template=template,
        overrides=overrides,
        units=preview.units,
        preconds=preconds,
        now=now,
    )
    return draft_id, preview


def _invalid_form(request: Request, snapshot_id: str, template: str, message: str) -> Response:
    """Re-render the pattern form with a 422 INVALID_INPUT error."""
    context = {
        "snapshot_id": snapshot_id,
        "template": template,
        "vocab": sorted(PLACEHOLDERS),
        "error": {"code": "INVALID_INPUT", "message": message},
    }
    templates = request.app.state.templates
    return templates.TemplateResponse(request, "rename.html", context, status_code=422)


def _preview_page(
    request: Request,
    draft_id: str,
    preview: Preview,
    template: str,
    snapshot_id: str,
    overrides: Mapping[int, str],
) -> Response:
    """Render ``preview.html`` for the saved draft (PLAN §9.3 screen 3)."""
    context = {
        "draft_id": draft_id,
        "preview": preview,
        "template": template,
        "snapshot_id": snapshot_id,
        "overrides": overrides,
    }
    templates = request.app.state.templates
    return templates.TemplateResponse(request, "preview.html", context, status_code=200)


def preview_response(
    request: Request,
    conn: sqlite3.Connection,
    dconn: sqlite3.Connection,
    *,
    snapshot_id: str,
    template: str,
    overrides: Mapping[int, str],
) -> Response:
    """Answer a validated preview form (the route checked the template).

    A snapshot with no stored rows re-renders the form with 422 INVALID
    INPUT; otherwise the preview is planned, saved and rendered.
    """
    state = request.app.state
    if not selections.ids(dconn, snapshot_id):
        return _invalid_form(
            request,
            snapshot_id,
            template,
            f"snapshot {snapshot_id} not found: the selection may have expired",
        )
    draft_id, preview = build_draft(
        conn,
        dconn,
        root=state.library_root,
        snapshot_id=snapshot_id,
        template=template,
        overrides=overrides,
        now=_utcnow(),
    )
    return _preview_page(request, draft_id, preview, template, snapshot_id, overrides)
