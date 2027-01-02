"""The pattern draft's scratch rows for the confirm (PLAN §6.4, P4-6 part 2).

Confirming a pattern draft (the scratch ``drafts`` row: a uuid ``draft_id``
plus ``units_json``, saved by
:mod:`~organize_music.web.rename_preview_store`) turns it into the scratch
``batches`` and ``operations`` rows the batch handler
(:mod:`~organize_music.ops.batch_handler`) reads by integer ``batch_id`` —
the handler's draft loader is unchanged. This module is the writer: a pure
mapping from the draft's units to the operations row tuples
(:func:`rows_for`, one row per step of every ``'ok'``/``'renamed_copy'``
unit) and the one transaction that writes the ``batches`` row (explicit
``batch_id``) with them and deletes the consumed ``drafts`` row
(:func:`write_rows`).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence

# The kind of both rows: the scratch ``batches`` table mirrors the library's
# CHECK ('rename','edit','undo','quarantine'), so the drafts-table kind
# 'pattern' does not go here.
KIND = "rename"

# The unit statuses whose steps become operations rows: the preview's
# UNIT_STATUSES minus the statuses that plan no move.
_OP_STATUSES = frozenset({"ok", "renamed_copy"})

# One operations INSERT tuple, in the column order :func:`write_rows` binds
# them to (batch_id, state, created_at and updated_at are bound there).
OpRow = tuple[int, int, int, str, str, int, int, int, str]


def op_rows_for(unit: Mapping[str, object], unit_seq: int) -> list[OpRow]:
    """The operations rows of one draft unit, or none.

    A unit contributes one row per step only when its ``status`` is
    ``'ok'`` or ``'renamed_copy'`` (``'unchanged'``, ``'invalid'`` and
    ``'unsupported'`` plan no move); ``step_seq`` runs over the unit's
    steps, and ``unit_seq`` is the unit's position in the draft's units
    list. ``params_json`` is the step's ``params`` as the preview
    stored it; the ``expect_*`` values are the unit's captured
    preconditions.
    """
    if unit.get("status") not in _OP_STATUSES:
        return []
    steps = unit.get("steps") or []
    rows: list[OpRow] = []
    for step_seq, step in enumerate(steps):
        params = step.get("params") or {}
        rows.append(
            (
                int(unit["file_id"]),
                unit_seq,
                step_seq,
                str(step.get("kind") or "move"),
                str(unit.get("expect_path") or unit.get("current") or ""),
                int(unit.get("size") or 0),
                int(unit.get("mtime") or 0),
                int(unit.get("row_version") or 0),
                json.dumps(params),
            )
        )
    return rows


def rows_for(units: Sequence[Mapping[str, object]]) -> list[OpRow]:
    """Every operation row of the draft's units, in list order.

    ``unit_seq`` is the unit's position in ``units`` (a skipped unit takes
    its position without producing a row); ``step_seq`` runs over the
    unit's steps.
    """
    rows: list[OpRow] = []
    for unit_seq, unit in enumerate(units):
        rows.extend(op_rows_for(unit, unit_seq))
    return rows


def description_for(request_json: str | None) -> str:
    """The batch description from the validated request (its template).

    The ``drafts`` row has no description column; both rows (the library
    reservation and the scratch draft) describe themselves by the template
    the preview was planned with.
    """
    try:
        request = json.loads(request_json or "{}")
    except json.JSONDecodeError:
        return "rename by pattern"
    template = request.get("template") if isinstance(request, dict) else None
    if isinstance(template, str) and template.strip():
        return f"rename by pattern {template}"
    return "rename by pattern"


def write_rows(
    dconn: sqlite3.Connection,
    *,
    batch_id: int,
    draft_id: str,
    description: str,
    request_json: str,
    units: Sequence[Mapping[str, object]],
    kind: str = KIND,
    now: str,
) -> None:
    """Write the scratch rows of a confirmed pattern draft, in one transaction.

    ``dconn`` is the scratch database: the ``batches`` row with the explicit
    ``batch_id`` (the library reservation id the job carries) in the
    ``'draft'`` state, the operations rows of the units (``'planned'``),
    then the consumed ``drafts`` row deleted. ``kind`` is the kind of the
    scratch row (:data:`KIND`, 'rename', by default; the quarantine confirm
    passes 'quarantine', cpc.8). A failure rolls the whole transaction back
    — the draft survives and the confirm can be retried.
    """
    ops = rows_for(units)
    dconn.execute("BEGIN")
    try:
        dconn.execute(
            "INSERT INTO batches (batch_id, kind, state, description, request_json, "
            "created_at) VALUES (?, ?, 'draft', ?, ?, ?)",
            (batch_id, kind, description, request_json, now),
        )
        if ops:
            dconn.executemany(
                "INSERT INTO operations (batch_id, file_id, unit_seq, step_seq, kind, "
                "state, expect_path, expect_size, expect_mtime_ns, expect_row_version, "
                "params_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'planned', ?, ?, ?, ?, ?, ?, ?)",
                [(batch_id, *row, now, now) for row in ops],
            )
        dconn.execute("DELETE FROM drafts WHERE draft_id = ?", (draft_id,))
        dconn.commit()
    except BaseException:
        dconn.rollback()
        raise


def delete_rows(dconn: sqlite3.Connection, batch_id: int) -> None:
    """Delete a scratch batch's rows (the confirm's cleanup; no-op when
    absent)."""
    dconn.execute("DELETE FROM operations WHERE batch_id = ?", (batch_id,))
    dconn.execute("DELETE FROM batches WHERE batch_id = ?", (batch_id,))
    dconn.commit()
