"""The batch job handler: a confirmed draft becomes a running batch (PLAN §6.4, P4-4).

Confirm enqueues a ``batch`` job carrying the draft id (the draft batch in
``state_dir/drafts.db``, in the job row's ``batch_id`` column). The handler
re-checks each unit's first-step ``expect_row_version`` against
``library.db``: any mismatch -- or a missing ``files`` row -- fails the job
with ``PREVIEW_STALE`` and writes nothing, so the UI offers to re-preview. A
fresh draft is consumed (deleted from ``drafts.db`` before the copy, so a
crash in between loses the draft but changes nothing), its batch and
planned ops are copied into ``library.db`` in one transaction in the
``'confirmed'`` state, and :func:`~organize_music.ops.batch_runner.run_batch`
executes them, with the plan's stop and cancel rules.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from organize_music.config import Config
from organize_music.db import drafts_db
from organize_music.errors import ErrorCode
from organize_music.fsops.protocol import RealFs
from organize_music.jobs import utcnow
from organize_music.jobs.worker import JobContext, JobResult
from organize_music.mount import unmounted_mount_point
from organize_music.ops.batch_runner import BatchResult, run_batch
from organize_music.ops.context import OpContext
from organize_music.ops.mirror import make_mirror
from organize_music.ops.oplog_repo import OplogRepo

__all__ = ["batch_handler"]


@dataclass(frozen=True)
class _Draft:
    """A draft batch from ``drafts.db``: the batch row's columns plus its
    planned ops (in unit order)."""

    kind: str
    description: str
    request_json: str
    ops: list[sqlite3.Row]


def batch_handler(ctx: JobContext, config: Config) -> JobResult:
    """The ``batch`` job handler (PLAN §6.4, P4-4). See the module docstring."""
    # Gate: a declared mount point that is not mounted refuses the whole job
    # (PLAN §6.4 "Startup"); it never touches drafts or rows while out.
    if unmounted_mount_point(config.library_mount, config.library_mount_is_mount_point):
        return _fail(
            ErrorCode.LIBRARY_NOT_MOUNTED,
            f"library mount point is not mounted: {config.library_mount}",
        )
    root = config.library
    if root is None:
        return _fail(ErrorCode.INTERNAL, "no library configured")
    draft_id = ctx.job.batch_id
    if draft_id is None:
        return _fail(ErrorCode.INTERNAL, f"batch job {ctx.job.job_id} carries no draft id")
    dconn = drafts_db.open_drafts(config.state_dir / drafts_db.NAME)
    try:
        draft = _load_draft(dconn, draft_id)
        if draft is None:
            return _fail(ErrorCode.INTERNAL, f"no draft batch {draft_id} in {drafts_db.NAME}")
        stale = _stale_file_ids(ctx.conn, draft.ops)
        if stale:
            # The rows changed since the preview: fail, write nothing, and
            # keep the draft so the UI offers to re-preview (PLAN §6.4).
            return _fail(
                ErrorCode.PREVIEW_STALE,
                f"{len(stale)} of {len(draft.ops)} planned ops changed since the preview",
            )
        if draft.kind == "quarantine" and config.quarantine is None:
            # No quarantine directory configured: fail the job before the
            # draft is consumed, so nothing is written (plan C4); the op-level
            # defense in ``move._planned`` covers a direct ``run_move``.
            return _fail(ErrorCode.INTERNAL, "no quarantine directory configured")
        # Consumed before the copy: a crash in between loses the draft but
        # changes nothing.
        _delete_draft(dconn, draft_id)
    finally:
        dconn.close()
    try:
        lib_batch_id = _copy_batch(ctx.conn, draft_id, draft)
    except ValueError as exc:
        # A copy that refuses to adopt an already-moved-on row (a retried job).
        return _fail(ErrorCode.INTERNAL, str(exc))
    opctx = _op_context(ctx.conn, config, root)
    result = run_batch(lib_batch_id, opctx, ctx)
    return _job_result(ctx.conn, lib_batch_id, result)


def _fail(code: ErrorCode, detail: str) -> JobResult:
    """A failed job with a PLAN §8 error code (nothing was written)."""
    return JobResult(state="failed", error=(code.value, detail))


def _load_draft(dconn: sqlite3.Connection, draft_id: int) -> _Draft | None:
    """The draft batch and all its planned ops (in unit order), or ``None``.

    A missing ``batches`` table (the scratch file predates the web draft
    module) means a missing draft.
    """
    has = dconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'batches'"
    ).fetchone()
    if has is None:
        return None
    batch = dconn.execute(
        "SELECT kind, description, request_json FROM batches WHERE batch_id = ?", (draft_id,)
    ).fetchone()
    if batch is None:
        return None
    ops = dconn.execute(
        "SELECT file_id, unit_seq, step_seq, kind, expect_path, expect_size, "
        "expect_mtime_ns, expect_row_version, params_json FROM operations "
        "WHERE batch_id = ? ORDER BY unit_seq, step_seq",
        (draft_id,),
    ).fetchall()
    return _Draft(batch["kind"], batch["description"], batch["request_json"], ops)


def _stale_file_ids(conn: sqlite3.Connection, ops: list[sqlite3.Row]) -> list[int]:
    """The file ids whose ``files`` row changed since the preview, or is gone.

    Only each unit's first step is checked: a later step's ``expect_*``
    describes the state the earlier steps of the same unit produce (a move
    after a retag expects the post-retag size, mtime and row version), so it
    cannot signal preview staleness; the unit precheck and the step's own
    runner recheck it before acting (``ops/unit_precheck.py``).
    """
    stale: list[int] = []
    checked: set[int] = set()
    for op in ops:
        if op["unit_seq"] in checked:
            continue
        checked.add(op["unit_seq"])
        row = conn.execute(
            "SELECT row_version FROM files WHERE file_id = ?", (op["file_id"],)
        ).fetchone()
        if row is None or int(row["row_version"]) != int(op["expect_row_version"]):
            stale.append(int(op["file_id"]))
    return stale


def _delete_draft(dconn: sqlite3.Connection, draft_id: int) -> None:
    """Delete the consumed draft batch with its operations (one transaction)."""
    dconn.execute("DELETE FROM operations WHERE batch_id = ?", (draft_id,))
    dconn.execute("DELETE FROM batches WHERE batch_id = ?", (draft_id,))
    dconn.commit()


def _copy_batch(conn: sqlite3.Connection, draft_id: int, draft: _Draft) -> int:
    """Copy the draft batch and its ops into ``library.db`` in one transaction.

    A ``batches`` row with the draft's id (the confirm's reservation,
    ``'discarded'``) is adopted in place as the ``'confirmed'`` batch, so
    one row remains and the job points at it; a row already
    ``'confirmed'`` or later refuses the copy (a retried job); otherwise
    the batch is a new ``'confirmed'`` row (the runner moves it to
    ``'running'``). Every op keeps its ``expect_*`` precondition and
    ``params_json`` verbatim; a failure rolls the whole copy back: no
    half-copied batch.
    """
    now = utcnow()
    conn.execute("BEGIN")
    try:
        row = conn.execute("SELECT state FROM batches WHERE batch_id = ?", (draft_id,)).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO batches (kind, state, description, request_json, "
                "created_at, confirmed_at) VALUES (?, 'confirmed', ?, ?, ?, ?)",
                (draft.kind, draft.description, draft.request_json, now, now),
            )
            batch_id = int(cur.lastrowid)
        elif row["state"] not in ("draft", "discarded"):
            raise ValueError(f"batch {draft_id} is already {row['state']!r}; adopt refused")
        else:
            conn.execute(
                "UPDATE batches SET kind = ?, state = 'confirmed', description = ?, "
                "request_json = ?, confirmed_at = ? WHERE batch_id = ?",
                (draft.kind, draft.description, draft.request_json, now, draft_id),
            )
            batch_id = draft_id
        # _load_draft's SELECT orders the op columns exactly as this INSERT,
        # so iterating the row yields the values in that order.
        conn.executemany(
            "INSERT INTO operations (batch_id, file_id, unit_seq, step_seq, kind, "
            "state, expect_path, expect_size, expect_mtime_ns, expect_row_version, "
            "params_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'planned', ?, ?, ?, ?, ?, ?, ?)",
            [(batch_id, *tuple(op), now, now) for op in draft.ops],
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return batch_id


def _op_context(conn: sqlite3.Connection, config: Config, root: Path) -> OpContext:
    """The environment ``run_batch`` executes the copied ops in (PLAN §6.2)."""
    return OpContext(
        root=root,
        work_dir=config.work_dir,
        purge_dir=config.purge_dir,
        fs=RealFs(),
        oplog=OplogRepo(conn, mirror=make_mirror(config.work_dir, utcnow), clock=utcnow),
        conn=conn,
        clock=utcnow,
        quarantine_dir=config.quarantine,
    )


def _job_result(conn: sqlite3.Connection, batch_id: int, result: BatchResult) -> JobResult:
    """Map a settled ``BatchResult`` onto the job row (PLAN §6.4).

    The job ``succeeded``: it ran the batch to a settled state, and per-unit
    failures are counters in the result. A cancelled batch cancels the job.
    """
    state = conn.execute("SELECT state FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()[0]
    data: dict[str, object] = {
        "batch_id": batch_id,
        "state": state,
        "succeeded": result.succeeded,
        "failed": result.failed,
        "skipped": result.skipped,
        "partial": list(result.partial),
        "stopped_by": result.stopped_by,
        "messages": list(result.messages),
    }
    return JobResult(state="cancelled" if state == "cancelled" else "succeeded", result=data)
