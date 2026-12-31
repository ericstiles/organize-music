"""Per-step dispatch for the batch runner (PLAN §6.4 units, mau.15).

Edit batches mix retag and move steps for each file, so the runner runs
every planned step through the runner of its kind: ``'retag'`` ->
:func:`organize_music.ops.retag.run_retag`, ``'move'`` ->
:func:`organize_music.ops.move.run_move` (previously every step went
through ``run_move`` and a retag step was never executed).
:func:`run_step` maps a raised error the same way for every kind (both
ops drive the same fs primitives): ``OSError`` through
:func:`organize_music.fsops.errno_map.from_oserror`,
``DestinationExists`` as ``COLLISION``, ``UnsupportedPlatform`` as
``UNSUPPORTED_PLATFORM``; an unknown kind raises ``ValueError`` (the
``operations.kind`` check constraint allows only these two).
"""

from __future__ import annotations

from organize_music.errors import ErrorCode
from organize_music.fsops.errno_map import from_oserror
from organize_music.fsops.primitives import DestinationExists, UnsupportedPlatform
from organize_music.ops.context import OpContext
from organize_music.ops.move import run_move
from organize_music.ops.oplog_repo import Operation
from organize_music.ops.retag import run_retag
from organize_music.ops.states import TERMINAL

__all__ = ["run_step"]


def run_step(opctx: OpContext, op: Operation) -> tuple[str, str | None]:
    """Run one planned step to a terminal state; return ``(state, code)``.

    Dispatches on ``op.kind`` (``'retag'`` -> :func:`run_retag`,
    ``'move'`` -> :func:`run_move`); an unknown kind raises ``ValueError``.
    When the runner raises, the op is left durable and non-terminal for
    startup recovery (the contract ``ops/recover.py`` relies on) and the
    raised error is mapped: ``OSError`` through :func:`from_oserror`,
    ``DestinationExists`` as ``COLLISION``, ``UnsupportedPlatform`` as
    ``UNSUPPORTED_PLATFORM``.
    """
    # PLAN §6.4: retag before move within a unit. Resolved at call time so a
    # test that patches the module attribute patches the dispatch too.
    runner = {"retag": run_retag, "move": run_move}.get(op.kind)
    if runner is None:
        raise ValueError(f"unknown op kind: {op.kind!r}")
    try:
        final = runner(op, opctx)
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
