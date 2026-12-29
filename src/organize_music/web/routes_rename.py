"""Rename a selection by pattern from the UI: the pattern form and preview.

``GET /batches/rename`` renders the pattern form (a ``template`` input, the
short vocabulary help list from :mod:`organize_music.naming_vocab`, and a
hidden ``snapshot_id`` field filled from the query string).
``POST /batches/rename/preview`` parses the form (``snapshot_id``,
``template``, repeated ``override_<file_id>`` fields), validates the template
with ``naming_vocab.validate_template`` (an InvalidTemplate re-renders the
form with 422 INVALID_INPUT), then plans the selection, saves the units as a
draft in the scratch database and renders ``preview.html``
(:mod:`~organize_music.web.rename_preview_store`). The confirm route is
mounted from :mod:`~organize_music.web.rename_confirm_batch` (the module is
split off by the file-size limit; organize_music-dnl.14.2).
"""

from __future__ import annotations

import logging
import re
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from starlette.datastructures import FormData

from organize_music.db import drafts_db
from organize_music.db.connection import open_reader
from organize_music.naming_vocab import PLACEHOLDERS, InvalidTemplate, validate_template
from organize_music.web import rename_confirm_batch, rename_preview_store

router = APIRouter()
# The confirm side lives in its own module (file-size limit, P4-6).
router.include_router(rename_confirm_batch.router)

_LOG = logging.getLogger(__name__)

_OVERRIDES_PREFIX = "override_"

# Selection snapshot ids are uuid4 hex strings (organize_music.db.selections).
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def _open(request: Request) -> sqlite3.Connection | None:
    """A read-only connection to library.db for one request (None if unusable).

    Unusable is logged (plan §8): corrupt or unreadable at warning, a missing
    file — the expected fresh state — at info. The caller closes the
    connection: a sqlite connection may only be used from the thread that
    opened it, so the sync route and the async preview each own theirs
    (as routes_rename_one does).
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


def _form_page(
    request: Request,
    snapshot_id: str,
    template: str,
    error: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    """Render rename.html: the form, pre-filled, optionally with an error."""
    context = {
        "snapshot_id": snapshot_id,
        "template": template,
        "vocab": sorted(PLACEHOLDERS),
        "error": error,
    }
    return request.app.state.templates.TemplateResponse(
        request, "rename.html", context, status_code=status_code
    )


def _snapshot_problem(snapshot_id: str) -> str | None:
    """The error message for a missing or unreadable snapshot_id, or None."""
    if not snapshot_id.strip():
        return "snapshot_id is required: the selection snapshot id is missing"
    if not _HEX_RE.match(snapshot_id.strip()):
        return f"snapshot_id {snapshot_id!r} is unreadable: expected hex digits"
    return None


def _parse_overrides(form: FormData) -> dict[int, str]:
    """Per-file overrides: repeated fields named override_<file_id>.

    A suffix that is not an integer file id is ignored (it is not an override
    field); the collected overrides are applied to the rows by the preview.
    """
    overrides: dict[int, str] = {}
    for key, value in form.multi_items():
        if not key.startswith(_OVERRIDES_PREFIX):
            continue
        try:
            file_id = int(key[len(_OVERRIDES_PREFIX) :])
        except ValueError:
            continue
        overrides[file_id] = str(value)
    return overrides


@router.get("/batches/rename")
def rename_form(
    request: Request,
    conn: sqlite3.Connection | None = Depends(_open),
) -> Response:
    """``GET /batches/rename``: the pattern form; snapshot_id from the query string."""
    try:
        if conn is None:
            return _not_initialised(request)
        snapshot_id = request.query_params.get("snapshot_id", "")
        return _form_page(request, snapshot_id, "")
    finally:
        if conn is not None:
            conn.close()


@router.post("/batches/rename/preview")
async def rename_preview(
    request: Request,
) -> Response:
    """``POST /batches/rename/preview``: plan, save and render the preview.

    Parses the form (``snapshot_id``, ``template``, repeated
    ``override_<file_id>`` fields). A missing or unreadable snapshot_id, or an
    InvalidTemplate, re-renders the form with 422 INVALID_INPUT. Otherwise
    :func:`rename_preview_store.preview_response` plans the selection, saves
    the units as a draft (the only write; ``library.db`` is untouched) and
    renders ``preview.html`` (organize_music-dnl.14.7). The reader is opened
    in the handler, not as a dependency: this async body runs in the event
    loop thread, and a sqlite connection may only be used from the thread
    that opened it.
    """
    conn = _open(request)
    if conn is None:
        return _not_initialised(request)
    try:
        form = await request.form()
        snapshot_id = str(form.get("snapshot_id", "") or "")
        template = str(form.get("template", "") or "")
        overrides = _parse_overrides(form)
        problem = _snapshot_problem(snapshot_id)
        if problem is not None:
            return _form_page(
                request, snapshot_id, template, {"code": "INVALID_INPUT", "message": problem}, 422
            )
        try:
            validate_template(template)
        except InvalidTemplate as exc:
            return _form_page(
                request, snapshot_id, template, {"code": "INVALID_INPUT", "message": str(exc)}, 422
            )
        dconn = drafts_db.open_drafts(request.app.state.state_dir / drafts_db.NAME)
        try:
            return rename_preview_store.preview_response(
                request,
                conn,
                dconn,
                snapshot_id=snapshot_id,
                template=template,
                overrides=overrides,
            )
        finally:
            dconn.close()
    finally:
        conn.close()
