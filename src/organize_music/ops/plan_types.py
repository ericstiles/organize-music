"""Preview types for the pattern flow: planned steps and units (P4-2).

A preview is a list of :class:`PlannedUnit` — one per selected file — each
with a status, the file's current path, its planned destination and the
steps an executor would run (PLAN §6.2). This module is pure data; the
planner (:mod:`~organize_music.ops.plan_pattern`) fills it and the route
(P4-6) persists the units as a draft batch.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

# The kind of a move step (the op's ``kind`` in the draft op row).
MOVE = "move"

# The fixed statuses a :class:`PlannedUnit` may take.
UNIT_STATUSES = frozenset({"ok", "unchanged", "renamed_copy", "invalid", "unsupported"})


@dataclass(frozen=True)
class PlannedStep:
    """One executor step: a ``kind`` plus its ``params`` (PLAN §6.2).

    The pattern planner's move steps carry the preview subset ``{src, dst,
    via}``: the move op's starting ``params_json`` is the full ``{src, dst,
    via, created_dirs, dst_root}`` (plan §6.2,
    :func:`ops.move.plan_move_params`), but no op id exists yet, so the
    preview omits ``created_dirs`` and ``dst_root`` — the route recomputes
    the full params from the real op id when it persists the unit (as the
    rename tracer does in ``web/drafts.py``). ``via`` is the intermediate
    name of a case-only rename, else ``None``.

    The art planner's move steps instead carry the full five keys, and their
    ``dst_root`` is load-bearing — ``'library'`` or ``'purge'`` — and must
    survive persistence: the route copies the step's ``params`` verbatim and
    recomputes only the op-id-dependent keys (``via``), so a purged step's
    ``dst_root='purge'`` is never recomputed back to ``'library'``.
    """

    kind: str
    params: Mapping[str, object]


@dataclass(frozen=True)
class PlannedUnit:
    """One file's share of a pattern preview.

    ``status``: ``ok`` (moves to its proposed path, plain name free),
    ``unchanged`` (proposed equals current; no steps), ``renamed_copy``
    (collision; moved with a ``-copy-N`` suffix, plan C5), ``invalid``
    (a hand-typed override is not a safe relative path, or the template
    cannot render a safe path for this track), ``unsupported`` (the row
    cannot be moved: the file is missing or gone).
    ``current``: the file's current relative path (the last known one when
    the file is gone). ``proposed``: the planned destination — the
    C5-finalised destination for moved units (plain for ``ok``, where a
    purged art unit's ``proposed`` echoes its ``current`` path: the purge
    folder mirrors it, and the step's ``dst_root`` is the source of truth;
    ``-copy-N`` suffixed for ``renamed_copy``), the current path for
    ``unchanged`` units, the raw rejected override string for an
    ``invalid`` unit from an unsafe override (an ``invalid`` unit with no
    override, i.e. a template failure, holds ``None``), and ``None`` for
    ``unsupported`` units. ``steps``: empty unless the file moves — one
    move step when it does. ``message``: a short note for the preview
    (e.g. why the target was suffixed); empty when nothing to explain.
    """

    file_id: int
    status: str
    current: str
    proposed: str | None
    steps: tuple[PlannedStep, ...]
    message: str = ""
