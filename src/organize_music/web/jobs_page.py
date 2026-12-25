"""Connection and response helpers for the jobs page (P2-12).

Split from :mod:`~organize_music.web.routes_jobs` to keep both modules within
the 200-line limit (the same split ``files_page.py`` and ``batch_result.py``
use): the reader/writer connection dependencies and the PLAN §8 guard
answers. Writes follow the confirm route
(:mod:`~organize_music.web.rename_confirm`): when the process owns the writer
lock (``serve`` holds it for its lifetime) the request's connection writes
directly, otherwise it takes the lock (a second process holding it is a 503
``WRITER_BUSY``). A missing database or schema is a 503 ``NOT_INITIALISED``,
never a 500.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.responses import HTMLResponse

from organize_music.db.connection import WriterBusy, WriterLock, open_reader, open_writer
from organize_music.web.presentation import (
    _accept,
    _html_page,
    _templates,
    log_error,
    new_error_id,
    wants_json,
)

__all__ = ["NOT_FOUND", "NOT_INIT", "WRITER_BUSY", "guard", "not_initialised", "reader", "writer"]

_LOG = logging.getLogger(__name__)

# Web-level guard codes (PLAN §8: outside the batch error vocabulary).
NOT_INIT = ("NOT_INITIALISED", "run the scan first")
WRITER_BUSY = ("WRITER_BUSY", "another writer holds the lock")
NOT_FOUND = "NOT_FOUND"


def reader(request: Request) -> Iterator[sqlite3.Connection | None]:
    """A read-only connection to library.db for one request (None if unusable).

    ``open_reader`` is read-only, so a missing file raises on open and is
    caught here rather than creating the file. A present-but-unmigrated file
    opens fine but has no ``jobs`` table: the probe fails and None is
    yielded, so the route renders the 503 page. The connection is held for
    the handler and closed on exit.
    """
    db_path: Path = request.app.state.db_path
    conn: sqlite3.Connection | None = None
    try:
        conn = open_reader(db_path)
        conn.execute("SELECT 1 FROM jobs LIMIT 1")
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        conn = None
    if conn is None:
        yield None
        return
    try:
        yield conn
    finally:
        conn.close()


def writer(request: Request) -> tuple[sqlite3.Connection | None, tuple[str, str] | None]:
    """A write connection for one request, or (None, the guard error).

    When the process owns the writer lock (``serve``), the connection writes
    directly: a second in-process ``fcntl.flock`` is always denied. Otherwise
    take the lock, as the confirm route does (the connection is used after
    the lock is released, exactly like there). The connection is closed
    before any guard is returned; an unusable database is ``NOT_INIT``.
    """
    state = request.app.state
    db_path: Path = state.db_path
    if not db_path.is_file():
        return None, NOT_INIT
    try:
        if state.writer_lock is not None:
            conn = open_writer(db_path)
        else:
            try:
                with WriterLock(state.state_dir / "writer.lock"):
                    conn = open_writer(db_path)
            except WriterBusy:
                return None, WRITER_BUSY
    except sqlite3.Error as exc:
        _LOG.warning("could not open %s for writing: %s", db_path, exc)
        return None, NOT_INIT
    try:
        conn.execute("SELECT 1 FROM jobs LIMIT 1")  # the table may be empty
        ok = True
    except sqlite3.Error as exc:
        _LOG.warning("jobs probe failed: %s", exc)
        ok = False
    if not ok:
        conn.close()
        return None, NOT_INIT
    return conn, None


def guard(request: Request, status: int, code: str, message: str) -> Response:
    """The PLAN §8 answer to a web-level guard code (404, 409, 503).

    Guard codes sit outside the batch ``ErrorCode`` vocabulary, so no
    ``AppError`` exists for them: the answer mirrors ``presentation.answer``
    — the response envelope (the same shape) when the client prefers JSON,
    the error page otherwise. Every guard is logged as one JSON line.
    """
    error_id = new_error_id()
    log_error(code, request.url.path, error_id)
    if wants_json(_accept(request.scope)) or _templates(request.scope) is None:
        body = {"ok": False, "data": None, "error": {"code": code, "message": message}}
        return JSONResponse(body, status_code=status)
    return _html_page(request.scope, status, message)


def not_initialised(request: Request) -> HTMLResponse:
    """Render the 503 page shown before the library has been scanned."""
    template = request.app.state.templates
    return template.TemplateResponse(request, "not_initialised.html", status_code=503)
