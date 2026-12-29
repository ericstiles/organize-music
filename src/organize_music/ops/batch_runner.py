"""The batch runner: execute a confirmed batch unit by unit (PLAN §6.4, P4-4).

``run_batch`` drives the batch's planned operations through the move op in
``unit_seq`` order, applying the plan's stop and cancel rules: a per-unit
error (``PRECONDITION_FAILED``, ``COLLISION``, ``UNSUPPORTED_FORMAT`` or any
other non-stopping code) records the unit and the run continues; a
:data:`~organize_music.errors.STOPS_BATCH` code or three consecutive
``PERMISSION`` errors (a runner rule, deliberately not in ``STOPS_BATCH``)
marks the remaining planned ops ``skipped`` and ends the batch ``stopped``;
a cancel requested between units marks the remaining planned ops ``skipped``
and ends the batch ``cancelled``. The runner updates the batch's counters
and state (``completed``, ``completed_with_errors``, ``stopped``,
``cancelled``) and reports job progress between units. Art units are
gated by ``ArtGate`` in ``ops/batch_art.py`` in addition to the stop
and cancel rules (organize_music-dnl.10.3): the runner classifies the
batch's units with ``classify_units`` and runs an art unit only if
every audio unit from its source folder committed, otherwise it is
skipped.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

from organize_music.errors import STOPS_BATCH, ErrorCode
from organize_music.fsops.errno_map import from_oserror
from organize_music.fsops.primitives import DestinationExists, UnsupportedPlatform
from organize_music.jobs.worker import JobContext
from organize_music.ops.batch_art import classify_units
from organize_music.ops.context import OpContext
from organize_music.ops.dirs import kept_info_dir, kept_message
from organize_music.ops.move import run_move
from organize_music.ops.oplog_repo import Operation
from organize_music.ops.states import TERMINAL

__all__ = ["BatchResult", "run_batch"]

# PLAN §8 "Stops batch" column, keyed by code string.
_STOP_CODES = frozenset(code.value for code in STOPS_BATCH)
# PLAN §6.4: three consecutive PERMISSION failures stop the batch.
_PERMISSION = ErrorCode.PERMISSION.value
_CONSECUTIVE_LIMIT = 3
# A batch in one of these states is settled and must not be re-run.
_SETTLED = frozenset({"completed", "completed_with_errors", "stopped", "cancelled", "discarded"})


@dataclass(frozen=True)
class BatchResult:
    """The outcome of one ``run_batch`` run (PLAN §6.4).

    The counters count units (one per file): ``succeeded`` committed every
    step, ``failed`` committed no step and failed at least one, ``skipped``
    never ran (a stop or cancel). ``partial`` lists the ``unit_seq`` of
    units that committed at least one step and failed at least one (shown
    ``partial`` with a retry action); partial units count in the ``failed``
    counter of the batch row as well. ``stopped_by`` is the code that
    stopped the batch (a STOPS_BATCH code or ``PERMISSION``); ``None`` when
    the batch ran to the end or was cancelled. ``messages`` lists the
    folders cleanup could not remove because they hold only info files
    (`.nfo`, `.txt`, `.m3u`; PLAN §6.6) -- one per folder, in the order
    first kept -- empty when none.
    """

    succeeded: int
    failed: int
    skipped: int
    partial: tuple[int, ...]
    stopped_by: str | None
    messages: tuple[str, ...] = ()


def run_batch(batch_id: int, opctx: OpContext, job: JobContext) -> BatchResult:
    """Execute the batch's planned ops unit by unit and settle the batch row.

    ``job.cancelled()`` and ``job.report`` are checked between units (PLAN
    §6.4); an already settled batch is left untouched (empty result).
    """
    row = opctx.conn.execute("SELECT state FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
    if row is None:
        raise LookupError(f"no batch {batch_id}")
    if row["state"] in _SETTLED:
        # Already settled: a re-run must not zero the batch's counters.
        return BatchResult(succeeded=0, failed=0, skipped=0, partial=(), stopped_by=None)
    opctx.conn.execute("UPDATE batches SET state = 'running' WHERE batch_id = ?", (batch_id,))
    opctx.conn.commit()
    units = _planned_units(opctx, batch_id)
    total = len(units)
    succeeded = failed = skipped = 0
    partial: list[int] = []
    stopped_by: str | None = None
    cancelled = False
    permission_streak = 0
    kept_folders: dict[str, str] = {}  # rel dir -> result message (deduped)
    gate = classify_units(opctx.conn, units)
    committed_units: set[int] = set()
    for index, (unit_seq, ops) in enumerate(units, start=1):
        if job.cancelled():
            # Cancel takes effect between units (PLAN §6.4).
            cancelled = True
            skipped += total - index + 1
            _skip_ops(opctx, [op for _, rest in units[index - 1 :] for op in rest])
            job.report(index - 1, total)
            break
        if not gate.may_run(unit_seq, committed_units):
            # Art follows audio: this art unit's folder audio did not all commit,
            # so it is left exactly as found and counted in ``skipped``.
            _skip_ops(opctx, ops)
            skipped += 1
            job.report(index, total)
            continue
        committed = failed_steps = 0
        unit_stop: str | None = None
        for step, op in enumerate(ops):
            state, code = _run_step(opctx, op)
            if state == "committed":
                committed += 1
                permission_streak = 0
                _collect_kept(opctx, op, kept_folders)
                continue
            failed_steps += 1
            unit_stop = _stop_decision(code, permission_streak)
            permission_streak = permission_streak + 1 if code == _PERMISSION else 0
            if unit_stop is not None:
                _skip_ops(opctx, ops[step + 1 :])
                break
        job.report(index, total)
        if committed == 0 and failed_steps == 0:
            continue  # defensive: a unit always has at least one op
        if unit_stop is None and failed_steps == 0:
            succeeded += 1
            committed_units.add(unit_seq)
        elif committed > 0:
            partial.append(unit_seq)
            failed += 1
        else:
            failed += 1
        if unit_stop is not None:
            stopped_by = unit_stop
            skipped += total - index
            _skip_ops(opctx, [op for _, rest in units[index:] for op in rest])
            break
    if cancelled:
        state = "cancelled"
    elif stopped_by is not None:
        state = "stopped"
    elif failed == 0 and not partial and skipped == 0:
        state = "completed"
    else:
        state = "completed_with_errors"
    result = BatchResult(
        succeeded, failed, skipped, tuple(partial), stopped_by, tuple(kept_folders.values())
    )
    _settle(opctx, batch_id, state, total, result)
    return result


def _collect_kept(opctx: OpContext, op: Operation, kept: dict[str, str]) -> None:
    """Add a committed move's kept source folder to ``kept`` (deduped; PLAN §6.6)."""
    src_dir = op.expect_path.rsplit("/", 1)[0] if "/" in op.expect_path else ""
    kept_rel = kept_info_dir(opctx.root, src_dir)
    if kept_rel is not None:
        kept.setdefault(kept_rel, kept_message(kept_rel))


def _planned_units(opctx: OpContext, batch_id: int) -> list[tuple[int, list[Operation]]]:
    """The batch's planned ops, grouped by ``unit_seq`` in unit order."""
    rows = opctx.conn.execute(
        "SELECT op_id, unit_seq FROM operations WHERE batch_id = ? AND state = 'planned' "
        "ORDER BY unit_seq, step_seq",
        (batch_id,),
    ).fetchall()
    return [
        (int(seq), [opctx.oplog.get(int(r["op_id"])) for r in group])
        for seq, group in groupby(rows, key=lambda r: r["unit_seq"])
    ]


def _skip_ops(opctx: OpContext, ops: list[Operation]) -> None:
    """Mark every remaining planned op ``skipped`` (one durable transition each)."""
    for op in ops:
        opctx.oplog.transition(op.op_id, "skipped")


def _run_step(opctx: OpContext, op: Operation) -> tuple[str, str | None]:
    """Run one planned step to a terminal state; return ``(state, code)``.

    When ``run_move`` raises, the op is left durable and non-terminal for
    startup recovery (the contract ``web/rename_confirm`` relies on) and the
    raised error is mapped: ``OSError`` through :func:`from_oserror`,
    ``DestinationExists`` as ``COLLISION``, ``UnsupportedPlatform`` as
    ``UNSUPPORTED_PLATFORM``.
    """
    try:
        final = run_move(op, opctx)
    except OSError as exc:
        code = from_oserror(exc).code.value
    except DestinationExists:
        code = ErrorCode.COLLISION.value
    except UnsupportedPlatform:
        code = ErrorCode.UNSUPPORTED_PLATFORM.value
    else:
        return final.state, None if final.state == "committed" else final.error_code
    current = opctx.oplog.get(op.op_id)
    if current.state in TERMINAL:  # a terminal op after a raise: count its own state
        return current.state, current.error_code
    return current.state, code  # non-terminal: the op is left for recovery


def _stop_decision(code: str | None, streak: int) -> str | None:
    """The code that stops the batch for one failed step, if any (PLAN §6.4).

    A STOPS_BATCH code stops immediately; ``PERMISSION`` only when the
    consecutive streak reaches three; any other code records the unit and
    the run continues.
    """
    if code == _PERMISSION and streak + 1 >= _CONSECUTIVE_LIMIT:
        return _PERMISSION
    if code in _STOP_CODES:
        return code
    return None


def _settle(opctx: OpContext, batch_id: int, state: str, total: int, result: BatchResult) -> None:
    """Write the batch's terminal state, counters and ``finished_at``."""
    opctx.conn.execute(
        "UPDATE batches SET state = ?, total = ?, succeeded = ?, failed = ?, "
        "skipped = ?, finished_at = ? WHERE batch_id = ?",
        (state, total, result.succeeded, result.failed, result.skipped, opctx.clock(), batch_id),
    )
    opctx.conn.commit()
