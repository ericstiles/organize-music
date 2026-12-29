"""Rename a selection by pattern from the UI: the pattern form (PLAN §9.3 screen 3).

Part 2 of 3 of the rename-by-pattern preview page (organize_music-dnl.14.6,
itself part 1 of 4 of organize_music-dnl.14): ``GET /batches/rename`` renders
the pattern form (a ``template`` input, the short vocabulary help list from
:mod:`organize_music.naming_vocab`, and a hidden ``snapshot_id`` field filled
from the query string). ``POST /batches/rename/preview`` parses the form
(``snapshot_id``, ``template``, repeated ``override_<file_id>`` fields),
validates the template with ``naming_vocab.validate_template`` and, when it
raises InvalidTemplate, re-renders the form with 422 INVALID_INPUT carrying
the message. A valid template answers a plain 501 placeholder for now; part 3
(organize_music-dnl.14.7) replaces it with the real preview (draft save and
``preview.html``).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from starlette.datastructures import FormData

from organize_music.db.connection import open_reader
from organize_music.naming_vocab import PLACEHOLDERS, InvalidTemplate, validate_template

router = APIRouter()

_LOG = logging.getLogger(__name__)

_OVERRIDES_PREFIX = "override_"


def _reader(request: Request) -> Iterator[sqlite3.Connection | None]:
    """A read-only connection to library.db for one request (None if unusable).

    Unusable is logged (plan §8: every error is logged): present but corrupt or
    unreadable at warning; a missing file — the expected fresh state — at info.
    (Same handling as routes_rename_one._reader.)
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
    if conn is None:
        yield None
        return
    try:
        yield conn
    finally:
        conn.close()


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
    try:
        int(snapshot_id)
    except ValueError:
        return f"snapshot_id {snapshot_id!r} is unreadable: expected a number"
    return None


def _parse_overrides(form: FormData) -> dict[int, str]:
    """Per-file overrides: repeated fields named override_<file_id>.

    A suffix that is not an integer file id is ignored (it is not an override
    field); part 3 applies the collected overrides to the rows.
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
    conn: sqlite3.Connection | None = Depends(_reader),
) -> Response:
    """``GET /batches/rename``: the pattern form; snapshot_id from the query string."""
    if conn is None:
        return _not_initialised(request)
    snapshot_id = request.query_params.get("snapshot_id", "")
    return _form_page(request, snapshot_id, "")


@router.post("/batches/rename/preview")
async def rename_preview(
    request: Request,
    conn: sqlite3.Connection | None = Depends(_reader),
) -> Response:
    """``POST /batches/rename/preview``: validate the template.

    Parses the form (``snapshot_id``, ``template``, repeated
    ``override_<file_id>`` fields). A missing or unreadable snapshot_id, or an
    InvalidTemplate, re-renders the form with 422 INVALID_INPUT. A valid
    template answers a plain 501 placeholder for now (part 3,
    organize_music-dnl.14.7, builds and stores the preview).
    """
    if conn is None:
        return _not_initialised(request)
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
    return Response(
        f"preview not implemented in this part ({len(overrides)} override(s) parsed; "
        "part 3 builds the preview)",
        media_type="text/plain",
        status_code=501,
    )
