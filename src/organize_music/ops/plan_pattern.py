"""The pure pattern planner: selection + template -> planned move units.

Turns a selection (``TrackRow``s) and a template into a list of
:class:`PlannedUnit` for the preview (PLAN §12 phase 4; issues P4-2 /
C5 / C6). Pure: no disk access, no DB writes — the route (P4-6) passes
the taken collision keys (DB keys plus a disk listing, plan C5) and
persists the units as a draft batch.

For each row the planned destination is its override (a hand-typed
target, validated with :func:`paths.validate_relative`) or
``naming_vocab.render_path`` for the template. A destination equal to the
current path plans no step (``unchanged``). Otherwise the row's claim is
resolved by the C5 collision policy (:func:`copy_suffix.assign_suffixes`)
with the keys this batch itself vacates removed from the taken set: a
file that moves to a different key vacates its current key (so two files
may swap targets in one batch), while a case-only rename keeps its exFAT
key and vacates nothing.

Each moved unit gets one move step ``{src, dst, via}`` (PLAN §6.2). At
preview time no op id exists yet, so ``via`` (the intermediate name of a
case-only rename) is computed with the row's ``file_id`` as the hint; the
route recomputes the op's params with
:func:`ops.move.plan_move_params` from the real op id when it persists
the unit (as the rename tracer does in ``web/drafts.py``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass

from organize_music import naming_vocab, paths
from organize_music.db.track_rows import TrackRow
from organize_music.ops.copy_suffix import Claim, assign_suffixes
from organize_music.ops.move import plan_move_params
from organize_music.ops.plan_types import MOVE, PlannedStep, PlannedUnit

# The files-row statuses a move can be planned for. A 'changed' row (the
# disk differs from the row's snapshot) is planned too: the preview shows
# the intent and the move op re-checks its precondition at run time,
# failing PRECONDITION_FAILED so it can be re-previewed (plan C5).
_MOOVABLE = frozenset({"present", "changed"})


@dataclass(frozen=True)
class _Pending:
    """A row that moves; finalised once every claim is resolved."""

    row: TrackRow
    current: str
    proposed: str
    case_only: bool


def plan_pattern(
    rows: Sequence[TrackRow],
    template: str,
    overrides: Mapping[int, str],
    taken_keys: Set[str],
    multi_disc_albums: frozenset[tuple[str, str]],
) -> list[PlannedUnit]:
    """Plan one unit per row; the result follows the input order.

    Raises :class:`~organize_music.naming_vocab.InvalidTemplate` when the
    template itself is invalid (a whole-request failure the route maps to
    422). Per-row failures — an unsafe override, a template that cannot
    render a safe path for that row, a row that cannot be moved — become
    units with status ``invalid``/``unsupported`` and do not affect the
    rest of the batch.
    """
    naming_vocab.validate_template(template)
    slots: list[PlannedUnit | _Pending] = []
    vacated: set[str] = set()
    for row in rows:
        slots.append(_classify(row, template, overrides, multi_disc_albums, vacated))
    claims = [
        Claim(p.row.file_id, p.proposed, p.row.bitrate_kbps, already_there=p.case_only)
        for p in slots
        if isinstance(p, _Pending)
    ]
    finals = assign_suffixes(claims, taken_keys - vacated) if claims else {}
    return [
        _finalize(slot, finals[slot.row.file_id]) if isinstance(slot, _Pending) else slot
        for slot in slots
    ]


def _classify(
    row: TrackRow,
    template: str,
    overrides: Mapping[int, str],
    multi_disc_albums: frozenset[tuple[str, str]],
    vacated: set[str],
) -> PlannedUnit | _Pending:
    """One row: an early-exit unit, or a pending move awaiting C5."""
    if row.status not in _MOOVABLE or row.path is None:
        return PlannedUnit(
            row.file_id,
            "unsupported",
            row.path or row.last_path or "",
            None,
            (),
            _unsupported_message(row),
        )
    current = row.path
    try:
        proposed = _proposed(row, template, overrides, multi_disc_albums)
    except (paths.InvalidPath, naming_vocab.InvalidTemplate) as exc:
        return PlannedUnit(
            row.file_id, "invalid", current, overrides.get(row.file_id), (), str(exc)
        )
    if proposed == current:
        return PlannedUnit(row.file_id, "unchanged", current, proposed, ())
    case_only = paths.is_case_only(current, proposed)
    if not case_only:
        vacated.add(paths.path_key(current))
    return _Pending(row, current, proposed, case_only)


def _proposed(
    row: TrackRow,
    template: str,
    overrides: Mapping[int, str],
    multi_disc_albums: frozenset[tuple[str, str]],
) -> str:
    """The row's planned destination: its override, else the rendered template.

    Raises :class:`paths.InvalidPath` (unsafe override) or
    :class:`~organize_music.naming_vocab.InvalidTemplate` (the template
    cannot render a safe path for this row).
    """
    raw = overrides.get(row.file_id)
    if raw is not None:
        return str(paths.validate_relative(raw))
    return naming_vocab.render_path(template, row.track, row.path or "", multi_disc_albums)


def _finalize(pending: _Pending, final: str) -> PlannedUnit:
    """One moved row after C5 assigned it its final destination."""
    changed = final != pending.proposed
    status = "renamed_copy" if changed else "ok"
    message = f"target already taken; renamed to {final}" if changed else ""
    params = plan_move_params(pending.current, final, str(pending.row.file_id))
    step = PlannedStep(MOVE, {"src": pending.current, "dst": final, "via": params["via"]})
    return PlannedUnit(pending.row.file_id, status, pending.current, final, (step,), message)


def _unsupported_message(row: TrackRow) -> str:
    if row.path is None:
        return "file has no recorded path; nothing to move"
    return f"row status is '{row.status}'; nothing to move"
