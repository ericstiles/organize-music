"""Routes for the files list page (PLAN §9.2 / §9.5, P2-11).

``GET /files`` renders one page of the library behind validated filters
(:class:`~organize_music.web.files_page.FilesFilters`): ``page`` (>= 1),
``size`` (1..200, default 100), ``sort`` (the :class:`SortKey` whitelist),
``dir`` (asc|desc), ``q`` (FTS), ``status``, ``ext``, ``missing_field`` and
``folder``, executed through :mod:`~organize_music.db.files_query`. The row
count is cached per filter for 30 s in-process (PLAN §9.5). An HTMX request
(``HX-Request: true``) gets the table fragment alone; a plain browser gets
the full page (filter bar, row checkboxes, "select all N matching", pager).

A read-only request must never create or change the database. When the
database is missing or its schema has not been applied yet, ``/files``
answers 503 with a short "run the scan first" page instead of a 500
traceback (organize_music-8gz). The page's rows and its total come from one
read transaction, so they always agree; a page number past the end
redirects (303) to the last real page (organize_music-hqd).
``POST /selections`` (P4-3) resolves the page's selection to a snapshot id;
its logic lives in :mod:`~organize_music.web.selections`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.responses import HTMLResponse, Response

from organize_music.db import files_query
from organize_music.db.connection import open_reader
from organize_music.db.files_query import FileQuery
from organize_music.db.files_repo import FileRow
from organize_music.web import selections as web_selections
from organize_music.web.files_page import FilesFilters, cached_count

router = APIRouter()


def _reader(request: Request) -> Iterator[sqlite3.Connection | None]:
    """Yield a read-only connection to ``library.db`` for one request.

    The connection is opened for the duration of the handler and closed on
    exit, so a single worker never holds an open connection between requests.
    ``open_reader`` is read-only, so a missing database raises and is caught
    here rather than creating the file; the handler then renders the 503 page.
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


@router.get("/", include_in_schema=False)
def index() -> RedirectResponse:
    """``GET /`` redirects to the files list."""
    return RedirectResponse(url="/files", status_code=307)


@router.get("/files")
def files(
    request: Request,
    filters: FilesFilters = Depends(),
    conn: sqlite3.Connection | None = Depends(_reader),
) -> Response:
    """``GET /files`` renders a filtered, sorted, paged view of the library.

    The filters are validated as a Pydantic model (invalid values are a 422);
    the rows come from :func:`~organize_music.db.files_query.query`, the total
    from the 30 s count cache. A page past the last one redirects (303) to
    the last page, keeping every filter; an HTMX request receives the table
    fragment alone, so a sortable header swaps just the table.
    """
    if conn is None:
        # The database is missing: a read-only request must not create it.
        return _not_initialised(request)

    fq = filters.to_query()
    try:
        rows, total = _page_and_total(conn, fq, filters)
    except sqlite3.OperationalError:
        # The file exists but the schema is not applied yet (a 0-byte file or
        # a partially migrated database): treat it as not initialised.
        return _not_initialised(request)

    pages = max(1, -(-total // filters.size))
    if filters.page > pages:
        return RedirectResponse(url=filters.url(page=pages), status_code=303)

    ctx = {
        "filters": filters,
        "rows": rows,
        "page": filters.page,
        "pages": pages,
        "total": total,
        "status_options": ("present", "missing", "changed", "gone"),
        "missing_field_options": list(files_query.MISSING_FIELDS),
    }
    template = request.app.state.templates
    if request.headers.get("HX-Request") == "true":
        # HTMX partial: the table fragment alone (no base layout).
        return template.TemplateResponse(request, "_files_table.html", ctx)
    return template.TemplateResponse(request, "files.html", ctx)


@router.post("/selections")
def create_selection(
    request: Request,
    body: web_selections.SelectionRequest,
    conn: sqlite3.Connection | None = Depends(_reader),
) -> Response:
    """Fix the page's selection as a snapshot (P4-3); answers {id, count}."""
    if conn is None:
        return _not_initialised(request)
    return web_selections.create_selection(request, body, conn)


def _page_and_total(
    conn: sqlite3.Connection, fq: FileQuery, filters: FilesFilters
) -> tuple[list[FileRow], int]:
    """One page and the total row count, read in a single transaction.

    The page rows and the (possibly cached) total are read inside one
    explicit read transaction (BEGIN ... COMMIT, ROLLBACK on error) on the
    reader connection, so they share one SQLite snapshot (WAL gives a
    consistent read): "N files / page X of Y" can never disagree, even if a
    scan commits between them. A cache hit performs no read of its own.
    """
    conn.execute("BEGIN")
    try:
        rows = files_query.query(conn, fq, (filters.page - 1) * filters.size, filters.size)
        total = cached_count(conn, fq)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return rows, total


def _not_initialised(request: Request) -> HTMLResponse:
    """Render the 503 page shown before the library has been scanned."""
    template = request.app.state.templates
    return template.TemplateResponse(request, "not_initialised.html", status_code=503)
