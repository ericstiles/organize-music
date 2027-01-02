"""Routes for the duplicates page (PLAN §9.2/§9.3, issue organize_music-8su.9).

``GET /dupes?page=`` renders one page (20 groups) of the duplicate groups of
the ``songs`` view (issue organize_music-8su.8), biggest reclaimable first,
with a summary header (groups, extra copies, reclaimable GB over ALL groups)
and each group's members (path, size, bitrate, artist, title); every path
links to ``/files/{id}``. The ``page`` parameter is validated as a Pydantic
model (``page=0`` or a non-integer is a 422 through the PLAN §8 handlers);
a page past the last one redirects (303) to the last real page, as ``/files``
does (organize_music-hqd). Read-only: a missing or schema-less database is a
503 "run the scan first" page, never a 500, and never creates the file.

No keeper choice or quarantine here (cpc, Phase 9): the page only shows the
groups. ``FileRow`` carries no ``bitrate_kbps`` (it is a raw column), so the
page fetches the bitrates of the visible members in one small query.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from starlette.responses import HTMLResponse, Response

from organize_music.db import dupes_query, likely_dupes_query
from organize_music.db.connection import open_reader
from organize_music.ops.plan_quarantine import QuarantineGroup, _keeper_of

# PLAN §9.3: 20 duplicate groups per page.
_PAGE_SIZE = 20
# Decimal GB, the same unit the CLI duplicates report uses
# (organize_music.dupes_report.BYTES_PER_GB).
_BYTES_PER_GB = 1_000_000_000
# SQLite binds at most 999 parameters on older versions; chunk IN lists so a
# group with hundreds of copies cannot overflow the limit.
_IN_CHUNK = 500

router = APIRouter()


class DupesPage(BaseModel):
    """The validated ``GET /dupes`` query string: ``page`` (>= 1)."""

    page: int = Field(default=1, ge=1)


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


@router.get("/dupes")
def dupes(
    request: Request,
    page: DupesPage = Depends(),
    conn: sqlite3.Connection | None = Depends(_reader),
) -> Response:
    """``GET /dupes`` renders one page of duplicate groups, biggest first.

    The groups, the group count and the summary are read in one read
    transaction (WAL gives a consistent snapshot), so "N groups / page X of
    Y" can never disagree with the groups shown. The summary header covers
    ALL groups, not just this page.
    """
    if conn is None:
        # The database is missing: a read-only request must not create it.
        return _not_initialised(request)

    conn.execute("BEGIN")
    try:
        groups = dupes_query.groups(conn, (page.page - 1) * _PAGE_SIZE, _PAGE_SIZE)
        count = dupes_query.group_count(conn)
        summary = dupes_query.summary(conn)
        bitrates = _member_bitrates(conn, groups)
        likely = likely_dupes_query.likely_dupes(conn)
    except sqlite3.OperationalError:
        # The file exists but the schema is not applied yet (a 0-byte file or
        # a partially migrated database): treat it as not initialised.
        conn.rollback()
        return _not_initialised(request)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()

    pages = max(1, math.ceil(count / _PAGE_SIZE))
    if page.page > pages:
        return RedirectResponse(url=f"/dupes?page={pages}", status_code=303)

    _, extra, reclaimable = summary
    ctx = {
        "groups": groups,
        "page": page.page,
        "pages": pages,
        "groups_total": summary[0],
        "extra_copies": extra,
        "reclaim_gb": f"{reclaimable / _BYTES_PER_GB:.2f}",
        "bitrates": bitrates,
        "suggested_keepers": _suggested_keepers(groups, bitrates),
        "quarantine_dir": request.app.state.quarantine_dir,
        "likely_groups": likely.groups[:_PAGE_SIZE],
        "likely_paths": likely.paths,
        "likely_count": likely.group_count,
    }
    template = request.app.state.templates
    return template.TemplateResponse(request, "dupes.html", ctx)


def _member_bitrates(
    conn: sqlite3.Connection, groups: list[dupes_query.DupGroup]
) -> dict[int, int]:
    """``file_id`` -> ``bitrate_kbps`` for every member of the page.

    ``bitrate_kbps`` is a raw column outside :class:`FileRow` (NULL until the
    hash read), so it is fetched here, in chunks of ``_IN_CHUNK`` ids.
    """
    ids = [m.file_id for g in groups for m in g.members]
    out: dict[int, int] = {}
    for start in range(0, len(ids), _IN_CHUNK):
        chunk = ids[start : start + _IN_CHUNK]
        marks = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT file_id, bitrate_kbps FROM files WHERE file_id IN ({marks})", chunk
        ).fetchall()
        for row in rows:
            if row["bitrate_kbps"] is not None:
                out[int(row["file_id"])] = int(row["bitrate_kbps"])
    return out


def _suggested_keepers(
    groups: list[dupes_query.DupGroup], bitrates: dict[int, int]
) -> dict[tuple[str, str], int | None]:
    """``(hash_kind, audio_hash)`` -> the D3 suggested keeper ``file_id`` (cpc.2).
    ``QuarantineGroup`` mirrors ``DupGroup``, so ``vars()`` retypes it in place."""
    out: dict[tuple[str, str], int | None] = {}
    for group in groups:
        keeper = _keeper_of(QuarantineGroup(**vars(group)), None, bitrates)
        out[(group.hash_kind, group.audio_hash)] = keeper.file_id if keeper else None
    return out


def _not_initialised(request: Request) -> HTMLResponse:
    """Render the 503 page shown before the library has been scanned."""
    template = request.app.state.templates
    return template.TemplateResponse(request, "not_initialised.html", status_code=503)
