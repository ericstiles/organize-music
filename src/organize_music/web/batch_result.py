"""Settle the one-op rename batch and render its result page (b8p.30, PLAN
§6.4/§9.4).

Extracted from :mod:`organize_music.web.rename_confirm` to keep that module
within the 200-line limit: :func:`settle_batch` counts the one op's outcome
into the library batch and ends it, and :func:`_ctx`/:func:`_render` build
and render the ``batch_result.html`` page.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from fastapi import Request
from fastapi.responses import Response

from organize_music.ops.oplog_repo import Operation
from organize_music.ops.states import TERMINAL
from organize_music.web import drafts


def _utcnow() -> str:
    """A UTC timestamp for the batch row."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _dst_of(params_json: str) -> str | None:
    try:
        return json.loads(params_json).get("dst")
    except (json.JSONDecodeError, AttributeError):
        return None


def settle_batch(conn: sqlite3.Connection, batch_id: int, op_state: str) -> None:
    """Count the one op's outcome into the batch and end it, keyed on state.

    ``committed`` ends the batch ``completed`` with one success (the success
    path); any other terminal state ends it ``completed_with_errors`` with
    one failure (the failed-terminal path); a non-terminal state (``planned``
    or ``ACTIVE``: ``run_move`` raised and left the op where it stopped) ends
    it ``stopped`` with one failure. The op is left active for startup
    recovery (the b8p.26 dispatcher re-runs it) and ``stopped`` is terminal
    for this tracer; re-tallying belongs to the dnl.10 batch runner.
    """
    if op_state == "committed":
        state, succeeded, failed = "completed", 1, 0
    elif op_state in TERMINAL:
        state, succeeded, failed = "completed_with_errors", 0, 1
    else:
        state, succeeded, failed = "stopped", 0, 1
    conn.execute(
        "UPDATE batches SET state = ?, total = 1, succeeded = ?, failed = ?, "
        "skipped = 0, finished_at = ? WHERE batch_id = ?",
        (state, succeeded, failed, _utcnow(), batch_id),
    )
    conn.commit()


def _settle_batch(conn: sqlite3.Connection, batch_id: int, final: Operation) -> None:
    """Count the one op's outcome into the batch and end it."""
    settle_batch(conn, batch_id, final.state)


def _ctx(
    batch_id: int,
    draft: drafts.Draft | None,
    final: Operation | None,
    halted: str | None,
    error: dict[str, str] | None,
) -> dict[str, object]:
    """The batch_result.html template context."""
    return {
        "batch_id": batch_id,
        "file_id": draft.file_id if draft else None,
        "old_path": draft.expect_path if draft else None,
        "new_path": _dst_of(draft.params_json) if draft else None,
        "state": final.state if final else None,
        "error_code": final.error_code if final else None,
        "halted": halted,
        "error": error,
    }


def _render(
    request: Request,
    batch_id: int,
    draft: drafts.Draft | None,
    final: Operation | None,
    halted: str | None,
    error: tuple[str, str] | None,
    status_code: int,
) -> Response:
    """Render batch_result.html for a confirm error or outcome."""
    template = request.app.state.templates
    err = {"code": error[0], "message": error[1]} if error else None
    context = _ctx(batch_id, draft, final, halted, err)
    return template.TemplateResponse(request, "batch_result.html", context, status_code=status_code)
