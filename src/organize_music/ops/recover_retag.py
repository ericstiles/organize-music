"""Crash recovery for the retag operation (PLAN §6.3 recovery table, P5-4).

After a crash, every non-terminal retag must be finished or undone safely:
:func:`recover_retag` applies the §6.3 recovery table row by row.  P, T and K
mean that an entry exists at the op's ``path``, ``tmp`` and ``parked`` names,
checked with :meth:`FsOps.entry_exists` on the *exact* names.  The two actions
that change the disk are each restricted to their one table row:
``discard_temp`` only while the original still matches its precondition and
nothing is parked, and the ``rename_noreplace(parked, path)`` roll back only
when the swap never happened and the temp is gone.  Whenever the picture
matches no row -- including two entries at once -- nothing is changed and the
op stops for a human as ``needs_attention``.
"""

from __future__ import annotations

import os
from pathlib import Path

from organize_music.ops.context import OpContext
from organize_music.ops.oplog_repo import Operation
from organize_music.ops.retag import _applied, _locs, _precondition_holds, run_retag
from organize_music.ops.states import TERMINAL


def recover_retag(op: Operation, ctx: OpContext) -> Operation:
    """Drive a non-terminal retag op to a terminal state, returning the row.

    ``planned`` retags never touched the disk before their first transition,
    so they are fully retryable and are re-run through :func:`run_retag`
    (which rechecks the precondition).  Terminal ops are returned unchanged,
    which makes a second recovery call a no-op.
    """
    op = ctx.oplog.get(op.op_id)
    if op.kind != "retag":
        raise ValueError(f"recover_retag: op {op.op_id} is a {op.kind!r} op, not a retag")
    if op.state == "planned":
        return run_retag(op, ctx)
    if op.state in TERMINAL:
        return op
    return _recover_active(op, ctx)


def _recover_active(op: Operation, ctx: OpContext) -> Operation:
    """The §6.3 recovery table for a retag in an active state, row by row.

    ``path`` resolves under the library root, ``tmp`` under the work
    directory and ``parked`` under the purge directory (``retag._locs``).
    """
    path, tmp, parked = _locs(ctx, op)
    p = ctx.fs.entry_exists(path.parent, path.name)
    t = ctx.fs.entry_exists(tmp.parent, tmp.name)
    k = ctx.fs.entry_exists(parked.parent, parked.name)

    if op.state in ("intent", "staged"):
        if p and k:
            # Two entries at once: never remove either; stop for a human.
            return _needs_attention(
                ctx, op, "two entries exist (path and parked); run fsck on the volume"
            )
        if p:
            if _precondition_holds(ctx, op):
                # Row 1: P matches the precondition, K absent.
                return _row1_discard_and_fail(op, ctx, t, tmp)
            # Row 2: P mismatch.
            return _needs_attention(
                ctx, op, "precondition mismatch: the file at path no longer matches the op"
            )
        # A parked original from an intent op matches no row (the park never
        # happened that early); a staged op may still finish the swap.
        if op.state == "staged" and k and t and _size_mtime_match(op, tmp):
            # Row 3: P absent, K present, T present (tmp size and mtime match).
            return _row3_finish_swap(op, ctx, tmp, path)
        return _needs_attention(ctx, op, "file not found at path and no safe recovery applies")

    # parked or applied
    if p:
        if k and _size_mtime_match(op, path):
            # Row 5: P present (matches tmp), K present.
            return _row5_commit(op, ctx)
        if k:
            return _needs_attention(
                ctx, op, "swapped file mismatch: something else is at the destination"
            )
        return _needs_attention(ctx, op, "entry at path but nothing parked; stopping for a human")
    # P absent
    if op.state == "parked" and k:
        if t and _size_mtime_match(op, tmp):
            # Row 3: P absent, K present, T present (tmp size and mtime match).
            return _row3_finish_swap(op, ctx, tmp, path)
        if not t:
            # Row 4: P absent, K present, T absent.
            return _row4_roll_back(op, ctx, parked, path)
    return _needs_attention(ctx, op, "file not found at path and no safe recovery applies")


def _size_mtime_match(op: Operation, path: Path) -> bool:
    """The file at ``path`` has the temp size and mtime the op recorded.

    ``None`` (an op that never reached ``staged``) never matches, so the
    swap rows cannot fire on an op that did not record its temp.
    """
    size = op.params.get("tmp_size")
    mtime_ns = op.params.get("tmp_mtime_ns")
    if size is None or mtime_ns is None:
        return False
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return False
    return st.st_size == size and st.st_mtime_ns == mtime_ns


def _row1_discard_and_fail(
    op: Operation, ctx: OpContext, tmp_present: bool, tmp: Path
) -> Operation:
    """Row 1: discard the temp if any, fail the op; the original is untouched."""
    if tmp_present:
        ctx.fs.discard_temp(ctx.work_dir, tmp)
    return ctx.oplog.transition(
        op.op_id,
        "failed",
        error=("INTERRUPTED", "copy or tag write was interrupted; the original is untouched"),
    )


def _row3_finish_swap(op: Operation, ctx: OpContext, tmp: Path, path: Path) -> Operation:
    """Row 3: the original is parked and the verified copy waits at tmp; finish it."""
    if op.state == "staged":
        # The park rename happened but its transition did not commit; record it.
        op = ctx.oplog.transition(op.op_id, "parked")
    ctx.fs.rename_noreplace(tmp, path)
    ctx.fs.fsync_dir(path.parent)
    op = ctx.oplog.transition(op.op_id, "applied")
    return _applied(op, ctx)


def _row4_roll_back(op: Operation, ctx: OpContext, parked: Path, path: Path) -> Operation:
    """Row 4: the swap never happened; restore the original from the purge folder."""
    ctx.fs.rename_noreplace(parked, path)
    ctx.fs.fsync_dir(path.parent)
    return ctx.oplog.transition(
        op.op_id, "failed", error=("INTERRUPTED", "swap was interrupted; the original is restored")
    )


def _row5_commit(op: Operation, ctx: OpContext) -> Operation:
    """Row 5: the swap is on disk (P matches the recorded temp, K present); commit."""
    if op.state == "parked":
        op = ctx.oplog.transition(op.op_id, "applied")
    return _applied(op, ctx)


def _needs_attention(ctx: OpContext, op: Operation, detail: str) -> Operation:
    """Terminal ``needs_attention`` with an explicit error pair."""
    return ctx.oplog.transition(op.op_id, "needs_attention", error=("NEEDS_ATTENTION", detail))
