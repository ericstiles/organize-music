"""POST /selections: resolve a selection to a server-side snapshot (P4-3).

The ``/files`` page's selection submits either the checked row ids or the
"select all N matching" request with the current filter. The endpoint
resolves the selection once, at preview time (PLAN §9.5), and stores it as
a snapshot in ``state_dir/drafts.db``; the answer is JSON with the snapshot
id and its size. The route lives in :mod:`~organize_music.web.routes_files`
(the ``/files`` page owns the selection form); its logic is here, which
keeps ``routes_files.py`` under the line limit.

Snapshots never touch ``library.db`` (PLAN §6.4: one writer); the request
holds the read-only library connection the route opened and only the
scratch database is written.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, field_validator

from organize_music.db import drafts_db, selections
from organize_music.db.files_query import MISSING_FIELDS, STATUSES, FileQuery, SortKey
from organize_music.errors import HTTP_STATUS, AppError, ErrorCode
from organize_music.web.presentation import (
    answer,
    envelope,
    log_error,
    new_error_id,
)

# The snapshot size cap passed through from the database edge (PLAN §9.5).
SNAPSHOT_CAP = selections.DEFAULT_CAP


class SelectionRequest(BaseModel):
    """The validated ``POST /selections`` body (PLAN §9.4 input validation).

    Exactly one of ``ids`` (the checked rows) and ``select_all`` (every row
    matching the filter fields) may be set — the handler enforces that; the
    filter fields are the ``/files`` page's filters (PLAN §9.2) and are
    validated against the same fixed sets as the page.
    """

    ids: list[int] | None = None
    select_all: bool = False
    q: str | None = None
    status: str | None = None
    ext: str | None = None
    missing_field: str | None = None
    folder: str | None = None
    sort: SortKey = SortKey.PATH
    dir: Literal["asc", "desc"] = "asc"

    @field_validator("q", "status", "ext", "missing_field", "folder")
    @classmethod
    def _blank_is_absent(cls, value: str | None) -> str | None:
        """An empty string (an untouched form field) means no value at all."""
        return value or None

    @field_validator("ids")
    @classmethod
    def _positive_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and any(i <= 0 for i in value):
            raise ValueError("ids must be positive file ids")
        return value

    @field_validator("status")
    @classmethod
    def _valid_status(cls, value: str | None) -> str | None:
        if value is not None and value not in STATUSES:
            raise ValueError(f"invalid status: {value!r}")
        return value

    @field_validator("missing_field")
    @classmethod
    def _valid_missing_field(cls, value: str | None) -> str | None:
        if value is not None and value not in MISSING_FIELDS:
            raise ValueError(f"invalid missing_field: {value!r}")
        return value

    def to_query(self) -> FileQuery:
        """The whitelisted :class:`FileQuery` the filter fields select."""
        return FileQuery(
            sort=self.sort,
            descending=self.dir == "desc",
            status=self.status,
            ext=self.ext,
            missing_field=self.missing_field,
            folder=self.folder,
            q=self.q,
        )


def _utcnow() -> str:
    """A UTC timestamp for the snapshot rows."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _invalid_input(request: Request, message: str) -> Response:
    """A 422 ``INVALID_INPUT`` (PLAN §8) as an explicit response.

    ``AppError`` is answered as a response here, never raised: it is a
    frozen dataclass, and the traceback restoration on the unwound
    generator dependency (``contextlib``) raises ``FrozenInstanceError``
    for a raised frozen instance (see ``web/errors.py``).
    """
    error_id = new_error_id()
    log_error(ErrorCode.INVALID_INPUT.value, request.url.path, error_id)
    error = AppError(ErrorCode.INVALID_INPUT, message)
    return answer(request.scope, HTTP_STATUS[ErrorCode.INVALID_INPUT], error, message)


def create_selection(
    request: Request, body: SelectionRequest, conn: sqlite3.Connection
) -> Response:
    """Resolve the selection to a snapshot; answer ``{snapshot_id, count}``.

    ``conn`` is the route's read-only connection to ``library.db`` (used
    only to resolve a ``select_all`` filter). The snapshot rows go to the
    scratch database.
    """
    if (body.ids is not None) == body.select_all:
        # Both set, or neither: a selection is one or the other.
        return _invalid_input(request, "exactly one of ids or select_all is required")
    state = request.app.state
    dconn = drafts_db.open_drafts(state.state_dir / drafts_db.NAME)
    try:
        try:
            if body.select_all:
                snapshot = selections.create(
                    dconn, _utcnow(), fq=body.to_query(), cap=SNAPSHOT_CAP, library=conn
                )
            else:
                snapshot = selections.create(dconn, _utcnow(), ids=body.ids, cap=SNAPSHOT_CAP)
        except ValueError as exc:
            return _invalid_input(request, str(exc))
        count = len(selections.ids(dconn, snapshot))
        return JSONResponse(envelope(True, {"snapshot_id": snapshot, "count": count}))
    finally:
        dconn.close()
