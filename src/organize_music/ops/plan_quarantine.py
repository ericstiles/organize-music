"""The pure quarantine planner: keeper rule, mirrored paths, ``-copy-N``.

``plan_quarantine`` turns exact-hash duplicate groups
(:class:`QuarantineGroup`, the planner's view of
``db.dupes_query.DupGroup``; the ``songs`` view) into a list of
:class:`PlannedUnit` — one per non-keeper member — for the quarantine
preview (QUARANTINE_PLAN.md D1/D3/D4, issue cpc.2). Pure: no disk, no
database, no fpcalc — the route (cpc.3) supplies the taken quarantine-side
collision keys (C5) and persists the units as a draft batch of kind
``'quarantine'`` that the batch handler and runner execute unchanged (cpc.1).

**Keeper (D3):** by default the fingerprint keeper ordering
(``_pick_keeper`` in ``fingerprint/grouping.py``): lossless ext > higher
``bitrate_kbps`` (``bitrates.get(file_id) or 0``) > larger ``size``, full
tie to the smallest ``(path_key or '', file_id)``. An override in
``keepers`` (keyed by ``(hash_kind, audio_hash)``) is honoured only when
the ``file_id`` is a member of that group; otherwise every member becomes
an ``invalid`` unit and the group is not quarantined (mirroring how
``plan_pattern`` keeps per-row failures out of the batch).

**Move shape (D1):** each non-keeper member is one move step with the full
five ``plan_move_params`` keys and ``dst_root='quarantine'`` —
``dst_root`` is load-bearing (the ``PlannedStep`` docstring in
``plan_types``): the file lands at ``quarantine_dir/<original path>``,
mirroring the folder structure. ``dst`` equals ``src`` as a string, so
``via`` is always ``None``.

**Collisions (D4, C5):** the claims over the planned dsts resolve with
:func:`copy_suffix.assign_suffixes` against the caller's ``taken_keys`` —
quarantine never vacates a destination key (the file leaves the library,
so the batch frees nothing on the quarantine side). Status is ``ok``
(plain mirrored name) or ``renamed_copy`` (suffixed); the result follows
the input order: groups in input order, members in ``path_key`` order.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass

from organize_music.db.files_repo import FileRow
from organize_music.fingerprint.grouping import LOSSLESS_EXTS
from organize_music.ops.copy_suffix import Claim, assign_suffixes
from organize_music.ops.move import plan_move_params
from organize_music.ops.plan_types import MOVE, PlannedStep, PlannedUnit

# The destination root a quarantined copy moves to (QUARANTINE_PLAN D1).
_QUARANTINE = "quarantine"
# The unit statuses that have a move step.
_MOVING = frozenset({"ok", "renamed_copy"})
# Decimal GB, the codebase's display convention (dupes_report, routes_dupes).
_BYTES_PER_GB = 1_000_000_000


@dataclass(frozen=True)
class QuarantineGroup:
    """One exact-hash duplicate group, in the planner's view.

    Mirrors ``db.dupes_query.DupGroup``: the hash pair, the size stats
    (``reclaimable`` is the space freed by keeping one copy) and the
    member rows; built from a ``DupGroup`` by the caller (cpc.3). The
    planner re-sorts the members by ``(path_key or '', file_id)``.
    """

    hash_kind: str
    audio_hash: str
    copies: int
    total_size: int
    reclaimable: int
    members: tuple[FileRow, ...]


@dataclass(frozen=True)
class _Pending:
    """A member that moves; finalised once every claim is resolved."""

    file_id: int
    current: str
    dest: str  # the mirrored destination (the current path) pre-C5
    bitrate: int | None


def _member_key(member: FileRow) -> tuple[str, int]:
    return (member.path_key or "", member.file_id)


def _keeper_of(
    group: QuarantineGroup,
    keepers: Mapping[tuple[str, str], int] | None,
    bitrates: Mapping[int, int],
) -> FileRow | None:
    """The group's keeper: the override, else the D3 default; ``None`` is a
    non-member override (the caller marks the group invalid)."""
    if keepers is not None:
        wanted = keepers.get((group.hash_kind, group.audio_hash))
        if wanted is not None:
            return next((m for m in group.members if m.file_id == wanted), None)
    members = sorted(group.members, key=_member_key)
    return max(
        members,
        key=lambda m: (m.ext.lower() in LOSSLESS_EXTS, bitrates.get(m.file_id) or 0, m.size),
    )


def _bad_keeper_message(group: QuarantineGroup, keepers: Mapping[tuple[str, str], int]) -> str:
    bad = keepers[(group.hash_kind, group.audio_hash)]
    return f"keeper {bad} is not a member of group ({group.hash_kind}, {group.audio_hash})"


def _plan_group(
    group: QuarantineGroup,
    keepers: Mapping[tuple[str, str], int] | None,
    bitrates: Mapping[int, int],
) -> list[PlannedUnit | _Pending]:
    """One group in member order: invalid units, or the moves minus the keeper."""
    members = sorted(group.members, key=_member_key)
    if len(members) < 2:
        return []  # a single copy is not a duplicate; nothing to quarantine
    keeper = _keeper_of(group, keepers, bitrates)
    if keeper is None:
        message = _bad_keeper_message(group, keepers)
        return [PlannedUnit(m.file_id, "invalid", m.path or "", None, (), message) for m in members]
    out: list[PlannedUnit | _Pending] = []
    for member in members:
        if member.file_id == keeper.file_id:
            continue
        if member.path is None:
            out.append(
                PlannedUnit(
                    member.file_id,
                    "unsupported",
                    member.last_path or "",
                    None,
                    (),
                    "file has no recorded path; nothing to move",
                )
            )
            continue
        out.append(_Pending(member.file_id, member.path, member.path, bitrates.get(member.file_id)))
    return out


def _finalize(pending: _Pending, final: str) -> PlannedUnit:
    """One moved member after C5 assigned it its final destination."""
    changed = final != pending.dest
    status = "renamed_copy" if changed else "ok"
    message = f"target already taken; renamed to {final}" if changed else ""
    base = plan_move_params(pending.current, final, str(pending.file_id))
    step = PlannedStep(MOVE, {**base, "dst_root": _QUARANTINE})
    return PlannedUnit(pending.file_id, status, pending.current, final, (step,), message)


def plan_quarantine(
    groups: Sequence[QuarantineGroup],
    keepers: Mapping[tuple[str, str], int] | None = None,
    bitrates: Mapping[int, int] | None = None,
    *,
    taken_keys: Set[str],
) -> list[PlannedUnit]:
    """Plan one unit per non-keeper member; the result follows the input order.

    ``keepers`` optionally overrides the D3 default keeper per group (keyed
    by ``(hash_kind, audio_hash)`` to the keeper's ``file_id``); ``bitrates``
    maps a member ``file_id`` to ``bitrate_kbps`` (an unknown bitrate ranks 0;
    ``None`` behaves as empty); ``taken_keys`` is the caller's set of taken
    quarantine-side collision keys (C5): live ``files.path_key``s plus any
    disk listing of the quarantine folder.

    Per-group failures (an override naming a non-member) become ``invalid``
    units; per-member failures (no recorded path) become ``unsupported``
    units; neither enters the C5 claims, so the rest of the batch is unaffected.
    """
    bitrates = bitrates or {}
    slots: list[PlannedUnit | _Pending] = []
    for group in groups:
        slots.extend(_plan_group(group, keepers, bitrates))
    claims = [Claim(p.file_id, p.dest, p.bitrate, False) for p in slots if isinstance(p, _Pending)]
    finals = assign_suffixes(claims, taken_keys) if claims else {}
    return [_finalize(p, finals[p.file_id]) if isinstance(p, _Pending) else p for p in slots]


def quarantine_description(units: Sequence[PlannedUnit], groups: Sequence[QuarantineGroup]) -> str:
    """The draft's description: the copies that actually move (the
    ``ok``/``renamed_copy`` units), the requested groups and the
    reclaimable bytes over them, e.g. ``"Quarantine 5 copies from 3
    duplicate groups (reclaims 1.90 GB)"`` (decimal GB)."""
    copies = sum(1 for unit in units if unit.status in _MOVING)
    reclaimable = sum(group.reclaimable for group in groups)
    return (
        f"Quarantine {copies} copies from {len(groups)} duplicate groups "
        f"(reclaims {reclaimable / _BYTES_PER_GB:.2f} GB)"
    )
