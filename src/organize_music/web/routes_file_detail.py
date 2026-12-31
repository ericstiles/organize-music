"""The read-only file detail page (P6-4, organize_music-20b).

``GET /files/{file_id}`` renders one file's stored tags with their
provenance sources, its raw tags, status and hash
(``templates/file_detail.html``, queried by
:func:`organize_music.db.file_detail_query.get_file_detail`). The request
opens ``library.db`` read-only (:func:`organize_music.db.connection.open_reader`)
and never writes or creates it: a missing or unmigrated database answers 503
(the same page ``/files`` shows), and an id the ``files`` table does not hold
answers 404 with the PLAN §8 guard (the same envelope or error page the jobs
page uses). The route stays small: organize_music-d6y.5 adds the history
timeline and undo buttons to this route and template.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from starlette.responses import HTMLResponse, Response

from organize_music.db.connection import open_reader
from organize_music.db.file_detail_query import FileDetail, get_file_detail
from organize_music.web import jobs_page

router = APIRouter()

# The eight tag fields the page renders: (column name, display label).
_TAG_FIELDS = (
    ("artist", "Artist"),
    ("album_artist", "Album artist"),
    ("album", "Album"),
    ("title", "Title"),
    ("track_number", "Track"),
    ("disc_number", "Disc"),
    ("year", "Year"),
    ("genre", "Genre"),
)


def _reader(request: Request) -> Iterator[sqlite3.Connection | None]:
    """Yield a read-only connection to ``library.db`` for one request.

    Copied from :func:`organize_music.web.routes_files._reader` (the design
    for this page calls for the copy, not a rewrite): the connection is
    opened for the duration of the handler and closed on exit. ``open_reader``
    is read-only, so a missing database raises and is caught here rather than
    creating the file; the handler then renders the 503 page.
    """
    db_path: Path = request.app.state.db_path
    conn: sqlite3.Connection | None = None
    try:
        conn = open_reader(db_path)
    except sqlite3.Error:
        conn = None
    if conn is None:
        yield None
        return
    try:
        yield conn
    finally:
        conn.close()


def _tag_rows(detail: FileDetail) -> list[tuple[str, object, str]]:
    """The Tags table rows ``(label, value, source)`` for the eight fields."""
    rows: list[tuple[str, object, str]] = []
    for name, label in _TAG_FIELDS:
        rows.append((label, getattr(detail, name), getattr(detail, f"{name}_src")))
    return rows


@router.get("/files/{file_id}")
def file_detail(
    request: Request,
    file_id: int,
    conn: sqlite3.Connection | None = Depends(_reader),
) -> Response:
    """``GET /files/{file_id}``: one file's tags with sources, raw tags, hash.

    A missing or unmigrated database answers 503 (the ``not_initialised``
    page, as ``/files``); an id the ``files`` table does not hold answers 404
    (the PLAN §8 guard). The page is read-only: the request opens the
    database read-only and leaves it byte-identical.
    """
    if conn is None:
        # The database is missing: a read-only request must not create it.
        return _not_initialised(request)
    try:
        detail = get_file_detail(conn, file_id)
    except sqlite3.OperationalError:
        # The file exists but the schema is not applied yet (a 0-byte file):
        # treat it as not initialised.
        return _not_initialised(request)
    if detail is None:
        return jobs_page.guard(request, 404, jobs_page.NOT_FOUND, f"no file with id {file_id}")
    template = request.app.state.templates
    ctx = {"detail": detail, "tag_rows": _tag_rows(detail)}
    return template.TemplateResponse(request, "file_detail.html", ctx)


def _not_initialised(request: Request) -> HTMLResponse:
    """Render the 503 page shown before the library has been scanned."""
    template = request.app.state.templates
    return template.TemplateResponse(request, "not_initialised.html", status_code=503)
