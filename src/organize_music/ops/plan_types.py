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

    A move step's params are ``{src, dst, via}`` — the same keys the move
    op's ``params_json`` starts with; ``via`` is the intermediate name for
    a case-only rename, else ``None``.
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
    the file is gone). ``proposed``: the planned destination, or ``None``
    when nothing can be planned. ``steps``: empty unless the file moves —
    one move step when it does. ``message``: a short note for the preview
    (e.g. why the target was suffixed); empty when nothing to explain.
    """

    file_id: int
    status: str
    current: str
    proposed: str | None
    steps: tuple[PlannedStep, ...]
    message: str = ""
