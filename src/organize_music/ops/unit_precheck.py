"""Unit precheck: what a unit needs before its first step (PLAN §6.4 units,
organize_music-mau.16).

PLAN §6.4 (Units): "All preconditions, collision checks, and space checks
for a unit run before its first disk change. A unit that fails before its
first change is ``failed`` with nothing touched."  :func:`precheck_unit` is
the pre-run half of that promise: before the unit's first step it checks
(1) the first step against the precondition that step captured, and
(2) the free space on the work volume for the whole unit at once (the
largest size any one step needs, plus the PLAN §6.3 reserve; a missing
work directory is not measured, see :func:`precheck_unit`).  A later
step's ``expect_*`` describes the state the earlier steps of the same unit
produce (a move after a retag expects the post-retag size, mtime and row
version), so it cannot be verified before the unit starts; that step's own
runner rechecks it right before it acts, as it always has.

The check writes nothing to disk or to the database.  The batch runner
calls it once per unit before the unit's first step: a unit that cannot
start has every op marked ``skipped``, is counted ``failed`` with nothing
touched, and a :data:`~organize_music.errors.STOPS_BATCH` code (such as
``OUT_OF_SPACE``) stops the batch so later units are skipped.
"""

from __future__ import annotations

import os

from organize_music.errors import AppError, ErrorCode
from organize_music.fsops.space import require_free
from organize_music.ops.context import OpContext
from organize_music.ops.oplog_repo import Operation
from organize_music.ops.retag import _precondition_holds

__all__ = ["precheck_unit"]


def precheck_unit(opctx: OpContext, ops: list[Operation]) -> str | None:
    """Check that a unit may start; return ``None`` when every step may run.

    Returns the error code of the first step that cannot run:
    ``PRECONDITION_FAILED`` when the unit's first step no longer matches
    the precondition it captured, ``OUT_OF_SPACE`` when the free space on
    the work volume (plus the PLAN §6.3 reserve) cannot cover the largest
    step of the unit.  When the work directory does not exist the space
    check is skipped (nothing to measure): the step that copies (a retag)
    rechecks the same condition when it acts, as it always has, and a
    pure rename needs no free space at all.  The check itself writes
    nothing.
    """
    if not _first_step_precondition(opctx, ops[0]):
        return ErrorCode.PRECONDITION_FAILED.value
    if opctx.work_dir.exists():
        try:
            # One space check for the whole unit: the largest size any one
            # step needs (``require_free`` adds the reserve on top).
            require_free(opctx.work_dir, max(op.expect_size for op in ops))
        except AppError as exc:
            return exc.code.value
    # A missing work directory is not measured here: the step that copies
    # (a retag) rechecks the same free-space condition when it acts, as it
    # always has, and a pure rename needs no free space at all.
    return None


def _first_step_precondition(opctx: OpContext, op: Operation) -> bool:
    """The §6.2/§6.3 precondition the first step rechecks before it acts.

    A retag step reuses the existing named check (``retag.
    _precondition_holds``); move inlines the identical check in
    ``move._planned`` (this slice may not edit move.py), so for a move op
    the three comparisons -- the file at ``expect_path``, its size and
    mtime, and the row's ``status``/``row_version`` -- run here.
    """
    if op.kind == "retag":
        return _precondition_holds(opctx, op)
    try:
        st = os.stat(opctx.root / op.expect_path)
    except FileNotFoundError:
        return False
    if st.st_size != op.expect_size or st.st_mtime_ns != op.expect_mtime_ns:
        return False
    row = opctx.conn.execute(
        "SELECT status, row_version FROM files WHERE file_id = ?", (op.file_id,)
    ).fetchone()
    return row is not None and row[0] == "present" and int(row[1]) == op.expect_row_version
