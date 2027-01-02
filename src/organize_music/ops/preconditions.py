"""The shared "precondition still holds" predicate for mutation ops
(organize_music-ugp).

An op captures its precondition at plan time: a snapshot of the library
as of that moment -- the file at ``expect_path`` (its ``st_size`` and
``st_mtime_ns``) and the ``files`` row behind it (``status = 'present'``
and ``row_version``).  Right before an op acts it must recheck that the
library still matches; a mismatch means the plan is stale and the op
must fail ``PRECONDITION_FAILED`` without acting (the caller owns the
failure handling; this predicate performs none of it).

The predicate fails closed -- a missing file or a missing row returns
``False`` -- and writes nothing (one ``stat``, one ``SELECT``), so it is
safe to run from an op's ``_planned`` step, from the unit precheck, or
from recovery.  It consolidates the three historical copies of the
comparisons: the inline check in ``move._planned``, the named
``retag._precondition_holds`` (kept as a thin delegation), and the
inline move check in ``unit_precheck._first_step_precondition``.
"""

from __future__ import annotations

import os

from organize_music.ops.context import OpContext
from organize_music.ops.oplog_repo import Operation

__all__ = ["precondition_holds"]


def precondition_holds(opctx: OpContext, op: Operation) -> bool:
    """The file and the row still match the precondition the op captured."""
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
