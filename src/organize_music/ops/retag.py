"""The retag operation: the library's second mutation kind (PLAN §6.3, P5-3).

A tag write is never in place: ``run_retag`` copies the file to a temp,
writes the new tags into the copy, then parks the original in the purge
folder (PLAN §6.9), and swaps the copy in. A verification failure discards
the temp and fails the op with ``INTERNAL``; the original is untouched.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from organize_music.audiohash import audio_hash
from organize_music.db import files_write_retag
from organize_music.errors import AppError
from organize_music.fsops.space import require_free
from organize_music.ops.context import OpContext
from organize_music.ops.oplog_repo import Operation
from organize_music.ops.states import TERMINAL
from organize_music.tag_reader import read_tags
from organize_music.tags.writer import SUPPORTED_EXTS, read_fields, write_fields


def plan_retag_params(
    op_id: int,
    path: str,
    before: Mapping[str, object],
    after: Mapping[str, object],
    expect_audio_hash: str,
    parked: str,
) -> dict[str, object]:
    """The ``params_json`` a retag op starts with (PLAN §6.3): ``tmp`` is
    ``work_dir/tmp/op-<op_id>.<ext>``; ``parked`` is the original's purge
    folder place, fixed by the planner at preview time (P5-5)."""
    name = path.rpartition("/")[2]
    dot = name.rfind(".")
    return {
        "path": path,
        "tmp": f"tmp/op-{op_id}.{name[dot + 1 :] if dot > 0 else ''}",
        "parked": parked,
        "parked_dirs": [],
        "before": dict(before),
        "after": dict(after),
        "expect_audio_hash": expect_audio_hash,
        "tmp_size": None,
        "tmp_mtime_ns": None,
    }


def run_retag(op: Operation, ctx: OpContext) -> Operation:
    """Drive ``op`` to a terminal state, returning the final operation row."""
    op = ctx.oplog.get(op.op_id)
    while op.state not in TERMINAL:
        op = _step(op, ctx)
    return ctx.oplog.get(op.op_id)


def _step(op: Operation, ctx: OpContext) -> Operation:
    """One durable step of the §6.3 table, keyed by the op's current state."""
    return {
        "planned": _planned,
        "intent": _intent,
        "staged": _staged,
        "parked": _parked,
        "applied": _applied,
    }[op.state](op, ctx)


def _locs(ctx: OpContext, op: Operation) -> tuple[Path, Path, Path]:
    """The op's three on-disk locations: (path, tmp, parked)."""
    return (
        ctx.root / op.expect_path,
        ctx.work_dir / str(op.params["tmp"]),
        ctx.purge_dir / str(op.params["parked"]),
    )


def _ext(op: Operation) -> str:
    name = op.expect_path.rpartition("/")[2]
    dot = name.rfind(".")
    return name[dot + 1 :].lower() if dot > 0 else ""


def _planned(op: Operation, ctx: OpContext) -> Operation:
    """Precondition, free space, format, parked freedom; then intent."""
    if not _precondition_holds(ctx, op):
        return _fail(ctx, op, "PRECONDITION_FAILED", mark_changed=True)
    try:
        require_free(ctx.work_dir, op.expect_size)
    except AppError as exc:
        return _fail(ctx, op, str(exc.code), mark_changed=False)
    if _ext(op) not in SUPPORTED_EXTS:
        return _fail(ctx, op, "UNSUPPORTED_FORMAT", mark_changed=False)
    _path, _tmp, parked = _locs(ctx, op)
    if ctx.fs.entry_exists(parked.parent, parked.name):
        return _fail(ctx, op, "PRECONDITION_FAILED", mark_changed=False)
    params = {**op.params, "parked_dirs": _missing_purge_dirs(ctx, op)}
    return ctx.oplog.transition(op.op_id, "intent", params=params)


def _precondition_holds(ctx: OpContext, op: Operation) -> bool:
    """The file and the row still match the precondition the op captured."""
    try:
        st = os.stat(_locs(ctx, op)[0])
    except FileNotFoundError:
        return False
    if st.st_size != op.expect_size or st.st_mtime_ns != op.expect_mtime_ns:
        return False
    sql = "SELECT status, row_version FROM files WHERE file_id = ?"
    row = ctx.conn.execute(sql, (op.file_id,)).fetchone()
    return row is not None and row[0] == "present" and int(row[1]) == op.expect_row_version


def _intent(op: Operation, ctx: OpContext) -> Operation:
    """Copy, write ``after`` into the copy, verify it, record its state."""
    path, tmp, _parked_path = _locs(ctx, op)
    ctx.fs.copy_new(path, tmp)
    ctx.fs.fsync_dir(tmp.parent)
    write_fields(tmp, _ext(op), op.params["after"])
    ctx.fs.fsync_file(tmp)
    ctx.fs.fsync_dir(tmp.parent)

    def discard(detail: str) -> Operation:
        ctx.fs.discard_temp(ctx.work_dir, tmp)
        return ctx.oplog.transition(op.op_id, "failed", error=("INTERNAL", detail))

    got = read_fields(tmp)
    for field, value in op.params["after"].items():
        ok = got.get(field) in (None, "") if value is None else got.get(field) == value
        if not ok:
            return discard(f"field {field!r} mismatch after tag write")
    digest, _kind = audio_hash(tmp, _ext(op))
    if digest != op.params["expect_audio_hash"]:
        return discard("audio hash mismatch after tag write")
    st = os.stat(tmp)
    params = {**op.params, "tmp_size": st.st_size, "tmp_mtime_ns": st.st_mtime_ns}
    return ctx.oplog.transition(op.op_id, "staged", params=params)


def _staged(op: Operation, ctx: OpContext) -> Operation:
    """Create the missing purge sub-folders, then park the original."""
    path, _tmp, parked = _locs(ctx, op)
    for d in op.params.get("parked_dirs") or []:
        ctx.fs.mkdir_one(Path(d))
    ctx.fs.rename_noreplace(path, parked)
    ctx.fs.fsync_dir(path.parent)
    ctx.fs.fsync_dir(parked.parent)
    return ctx.oplog.transition(op.op_id, "parked")


def _parked(op: Operation, ctx: OpContext) -> Operation:
    """Swap the verified copy into the library path."""
    path, tmp, _parked_path = _locs(ctx, op)
    ctx.fs.rename_noreplace(tmp, path)
    ctx.fs.fsync_dir(path.parent)
    return ctx.oplog.transition(op.op_id, "applied")


def _applied(op: Operation, ctx: OpContext) -> Operation:
    """Verify the swapped file, then commit the row update in one transaction."""
    path, _tmp, _parked_path = _locs(ctx, op)
    st = os.stat(path)
    size, mtime = st.st_size, st.st_mtime_ns
    if size != op.params["tmp_size"] or mtime != op.params["tmp_mtime_ns"]:
        return ctx.oplog.transition(
            op.op_id,
            "needs_attention",
            error=("NEEDS_ATTENTION", "swapped file mismatch"),
        )
    now, file_id, ver = ctx.clock(), op.file_id, op.expect_row_version
    raw, fields = json.dumps(read_tags(path).tags), read_fields(path)

    def update(conn: object) -> None:
        files_write_retag.update_after_retag(conn, file_id, ver, size, mtime, raw, fields, now)

    return ctx.oplog.transition(op.op_id, "committed", extra=update)


def _missing_purge_dirs(ctx: OpContext, op: Operation) -> list[str]:
    """Purge sub-folders to create for the parked path, top-most first."""
    root, parked = ctx.purge_dir, _locs(ctx, op)[2]
    missing, parent = [], parked.parent
    while parent != root and not parent.exists():
        missing.append(parent)
        parent = parent.parent
    return [str(p) for p in reversed(missing)]


def _fail(ctx: OpContext, op: Operation, code: str, mark_changed: bool) -> Operation:
    """Fail the op; when ``mark_changed`` the row is flipped to 'changed'."""
    if mark_changed:
        ctx.conn.execute(
            "UPDATE files SET status = 'changed', updated_at = ? WHERE file_id = ?",
            (ctx.clock(), op.file_id),
        )
        ctx.conn.commit()
    return ctx.oplog.transition(op.op_id, "failed", error=(code, code))
