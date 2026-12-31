"""The startup recovery dispatcher (PLAN §6.4, issue b8p.26 / catalogue P1-15).

At startup, before the worker accepts work, every operation in an ACTIVE
state (``intent``, ``staged``, ``parked``, ``applied``) must be driven to a
terminal one. :func:`recover_all` walks :meth:`OplogRepo.active_ops` and
dispatches by kind through :data:`_RECOVERIES`: a ``move`` goes through
:func:`recover_move`, a ``retag`` through :func:`recover_retag` (P5-4).  The
``operations`` schema admits exactly those two kinds today, so every admitted
kind is registered; a kind without a registered recovery (a future kind
before its recovery registers) stops for a human in terminal
``needs_attention``. The outcome counts into a :class:`RecoveryReport`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from organize_music.ops.context import OpContext
from organize_music.ops.oplog_repo import Operation
from organize_music.ops.recover_move import recover_move
from organize_music.ops.recover_retag import recover_retag


@dataclass(frozen=True)
class RecoveryReport:
    """The outcome of one :func:`recover_all` pass.

    ``committed`` and ``failed`` count the ops that reached those terminal
    states; ``needs_attention`` holds the op ids left for a human, in
    ``active_ops`` order (ascending ``op_id``).
    """

    committed: int
    failed: int
    needs_attention: tuple[int, ...]


# One recovery per operation kind (PLAN §6.2/§6.3); a kind missing from this
# table is handled by :func:`_no_recovery`, never dropped.
_RECOVERIES: dict[str, Callable[[Operation, OpContext], Operation]] = {
    "move": recover_move,
    "retag": recover_retag,
}


def recover_all(ctx: OpContext) -> RecoveryReport:
    """Recover every active op, dispatching by kind, and return the report.

    Each active op is driven to a terminal state: moves through
    :func:`recover_move`, retags through :func:`recover_retag`, any other
    kind straight to ``needs_attention``.  Under the current schema an active
    op can end only in ``committed``, ``failed`` or ``needs_attention``; any
    other outcome is an unhandled state-machine case and fails loudly rather
    than being silently dropped from the report. A second pass over a fully
    recovered library sees no active ops and is a no-op.
    """
    committed = 0
    failed = 0
    attention: list[int] = []
    for op in ctx.oplog.active_ops():
        final = _recover_one(ctx, op)
        if final.state == "committed":
            committed += 1
        elif final.state == "failed":
            failed += 1
        elif final.state == "needs_attention":
            attention.append(final.op_id)
        else:
            raise RuntimeError(
                f"recover_all: op {final.op_id} ended in {final.state!r} "
                f"(expected a committed, failed or needs_attention terminal)"
            )
    return RecoveryReport(committed=committed, failed=failed, needs_attention=tuple(attention))


def _recover_one(ctx: OpContext, op: Operation) -> Operation:
    """Dispatch one active op to its terminal state, by kind."""
    recovery = _RECOVERIES.get(op.kind)
    if recovery is None:
        return _no_recovery(ctx, op)
    return recovery(op, ctx)


def _no_recovery(ctx: OpContext, op: Operation) -> Operation:
    """Terminal ``needs_attention`` for a kind without a registered recovery.

    Every kind the ``operations`` schema admits today is registered in
    :data:`_RECOVERIES`; this guard covers a future kind before its recovery
    registers, so a new kind can never be dropped silently or run by a
    foreign recovery.
    """
    return ctx.oplog.transition(
        op.op_id,
        "needs_attention",
        error=("NEEDS_ATTENTION", f"no recovery registered for kind {op.kind!r}"),
    )
