"""The pure edit planner: 'set <field> to <value> on these files' (P5-5).

Turns an owner edit (PLAN §9.3 screen 4) into per-file :class:`PlannedUnit`s,
re-pathing files the pattern already organises (owner decision Q-8): a retag
op (PLAN §6.3) whose original parks in the purge folder (§6.9) plus, for an
already-organised row of a re-path request, a move step to the template
rendered with the edited value. Pure: no disk access, no DB writes — the
route (P5-7) passes ``taken_keys`` (the library's taken collision keys, C5)
and ``purge_taken`` (the purge folder's keys, §6.9) and persists the units.
Per row: unsupported extension or no path -> ``unsupported``; a value equal
to the current one -> ``unchanged``; else a ``retag`` step ``{before, after,
parked}`` (the current relative path, ``-copy-N``'d (C5) when taken) plus,
for an organised row, a ``move`` step (C5, minus the keys the batch vacates).
An organised row the template cannot render with the new value ->
``invalid``; a bad ``field``, ``value`` or template raises ``ValueError``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence, Set
from dataclasses import dataclass, replace

from organize_music import naming_vocab, paths
from organize_music.db.track_rows import TrackRow
from organize_music.metadata import MAX_YEAR, MIN_YEAR
from organize_music.models import FIELD_NAMES, MISSING, Field, Source
from organize_music.ops.copy_suffix import Claim, assign_suffixes
from organize_music.ops.move import plan_move_params
from organize_music.ops.plan_types import MOVE, PlannedStep, PlannedUnit
from organize_music.tags.writer import SUPPORTED_EXTS

__all__ = ["EDITABLE", "RETAG", "plan_edit", "validate_value"]

# The kind of a retag step (the op's ``kind`` in the draft op row).
RETAG = "retag"

# The fields an owner edit may write (PLAN C7: mp3 and m4a only).
EDITABLE: tuple[str, ...] = FIELD_NAMES

# Int fields and their allowed ranges (the writer reads them back as ints).
_POSITION = (1, 99)
_INT_FIELDS = {"track_number": _POSITION, "disc_number": _POSITION, "year": (MIN_YEAR, MAX_YEAR)}

_MAX_TEXT = 255  # PLAN §9.4: an edit value is at most 255 characters
_LEADING_INT = re.compile(r"\s*(\d+)")


def validate_value(field: str, value: str | int | None) -> None:
    """Raise ``ValueError`` when ``value`` is not writable for ``field``:
    ``None`` is always valid; ints in range; text <= 255 chars, no control chars."""
    if value is None:
        return
    if field in _INT_FIELDS:
        low, high = _INT_FIELDS[field]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{field} must be an integer in {low}..{high}, got {value!r}")
        return
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string, got {type(value).__name__}")
    if len(value) > _MAX_TEXT:
        raise ValueError(f"{field} too long: {len(value)} characters (max {_MAX_TEXT})")
    bad = next((ch for ch in value if unicodedata.category(ch) == "Cc"), None)
    if bad is not None:
        raise ValueError(f"{field} contains a control character (U+{ord(bad):04X})")


def _values_equal(field: str, old: object, value: object) -> bool:
    """Whether the row's current value equals ``value`` (int fields by leading
    integer: 3 equals '3' and '3/12'; text after stripping space)."""
    if old is None or value is None:
        return old is None and value is None
    if field in _INT_FIELDS:
        match = _LEADING_INT.match(str(old))
        got = int(match.group(1)) if match else None
        return got is not None and got == int(value)
    return str(old).strip() == value.strip()


@dataclass(frozen=True)
class _Pending:
    """A row that is retagged; finalised once the C5 claims are resolved."""

    row: TrackRow
    current: str
    old: object  # the row's current value of the edited field
    dest: str | None  # the plain move destination pre-C5 (None: no move)
    case_only: bool


def _flat_unit(row: TrackRow, status: str, proposed: str | None, message: str) -> PlannedUnit:
    """A step-less unit at the row's current (or last known) path."""
    return PlannedUnit(row.file_id, status, row.path or row.last_path or "", proposed, (), message)


def _classify(
    row: TrackRow,
    field: str,
    value: str | int | None,
    template: str | None,
    multi: frozenset[tuple[str, str]],
    vacated: set[str],
) -> PlannedUnit | _Pending:
    """One row: an early-exit unit, or a retag awaiting C5 resolution."""
    if row.ext not in SUPPORTED_EXTS or row.path is None:
        message = (
            "file has no recorded path; nothing to edit"
            if row.path is None
            else f"cannot tag a .{row.ext} file (only mp3 and m4a)"
        )
        return _flat_unit(row, "unsupported", None, message)
    current = row.path
    old = getattr(row.track, field).value
    if _values_equal(field, old, value):
        return PlannedUnit(row.file_id, "unchanged", current, current, ())
    dest: str | None = None
    if template is not None:
        try:
            rendered = naming_vocab.render_path(template, row.track, current, multi)
        except naming_vocab.InvalidTemplate:
            rendered = None  # the pattern cannot render this row: not organised
        if rendered == current:  # already organised: re-path the edited value
            edited = MISSING if value is None else Field(value=value, source=Source.TAG)
            try:
                dest = naming_vocab.render_path(
                    template, replace(row.track, **{field: edited}), current, multi
                )
            except naming_vocab.InvalidTemplate as exc:
                message = f"the pattern cannot render a safe path for the new value: {exc}"
                return _flat_unit(row, "invalid", None, message)
    if dest is not None and dest == current:
        dest = None  # the edit does not change the rendered path: no move
    case_only = dest is not None and paths.is_case_only(current, dest)
    if dest is not None and not case_only:
        vacated.add(paths.path_key(current))
    return _Pending(row, current, old, dest, case_only)


def _finalize(
    p: _Pending, field: str, value: str | int | None, parked: str, move_final: str | None
) -> PlannedUnit:
    """One retagged row after C5 resolved its parked and move paths."""
    retag = {"before": {field: p.old}, "after": {field: value}, "parked": parked}
    steps = [PlannedStep(RETAG, retag)]
    parts: list[str] = []
    if parked != p.current:
        parts.append(f"the original parks as {parked} (the plain name was taken)")
    if move_final is not None:
        move = plan_move_params(p.current, move_final, str(p.row.file_id))
        steps.append(PlannedStep(MOVE, {"src": p.current, "dst": move_final, "via": move["via"]}))
        if move_final != p.dest:
            parts.append(f"target already taken; renamed to {move_final}")
    status = "renamed_copy" if move_final is not None and move_final != p.dest else "ok"
    return PlannedUnit(
        p.row.file_id, status, p.current, move_final or p.current, tuple(steps), "; ".join(parts)
    )


def plan_edit(
    rows: Sequence[TrackRow],
    field: str,
    value: str | int | None,
    repath_template: str | None,
    taken_keys: Set[str],
    purge_taken: Set[str],
    multi_disc_albums: frozenset[tuple[str, str]],
) -> list[PlannedUnit]:
    """Plan one unit per row in input order; bad input raises ValueError."""
    if field not in EDITABLE:
        raise ValueError(f"field not editable: {field!r}")
    validate_value(field, value)
    if repath_template is not None:
        naming_vocab.validate_template(repath_template)
    vacated: set[str] = set()
    slots = [
        _classify(row, field, value, repath_template, multi_disc_albums, vacated) for row in rows
    ]
    pendings = [s for s in slots if isinstance(s, _Pending)]
    parked_finals = assign_suffixes(
        [Claim(p.row.file_id, p.current, p.row.bitrate_kbps, False) for p in pendings], purge_taken
    )
    moving = [p for p in pendings if p.dest is not None]
    move_finals = assign_suffixes(
        [Claim(p.row.file_id, p.dest, p.row.bitrate_kbps, p.case_only) for p in moving],
        taken_keys - vacated,
    )
    return [
        _finalize(
            slot, field, value, parked_finals[slot.row.file_id], move_finals.get(slot.row.file_id)
        )
        if isinstance(slot, _Pending)
        else slot
        for slot in slots
    ]
