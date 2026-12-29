"""The pure art-follows-audio planner: album art follows its audio (PLAN §6.8).

``plan_art`` turns the batch's audio units (``plan_pattern``'s output) and
the art rows into a list of :class:`PlannedUnit` — one per art row — that
the route (P4-6) appends after the audio units in the draft batch, so art
runs after its folder's audio. When it persists those units the route
copies each step's ``params`` verbatim — a purge step carries the full five
keys, ``dst_root`` included — rather than recomputing them the way the
rename tracer does at ``web/drafts.py:151`` (that recomputation always
yields ``dst_root='library'``, which would silently drop the purge intent;
see the ``PlannedStep`` docstring in ``plan_types``). Pure: no disk
access, no DB writes — the route supplies ``folder_audio_counts`` (every
folder's total audio count, batch or not — audio outside the batch still
counts), the taken collision keys (plan C5) and the ``identical`` callback
(whether the art at a destination is byte-identical to the row's file).

Rules (PLAN §6.8, Q-7): art in folder F moves only if the batch leaves no
audio in F (``folder_audio_counts[F]`` equals the batch's units leaving F;
units that cannot move, or that rename within F, still occupy it); to the
folder receiving the most of F's audio, ties to the first in sort order;
the art keeps its filename. Art directly in the library root never moves.
At the destination, byte-identical art → one move step into the **purge
folder** at the original relative path (PLAN §6.9; the step's ``dst_root``
is ``'purge'``, never deleted); different art → ``-copy-N`` via
``assign_suffixes`` (C5), with the keys this batch's moves vacate
subtracted (a case-only rename vacates nothing, as in ``plan_pattern``).
The result follows the input order; the caller appends it after the audio
units (PLAN §6.8).

Folder identity is the exFAT collision key (``path_key``: NFC + casefold):
a case-only rename keeps the audio in its folder, however it is spelled.

A row that cannot move yields an ``unchanged`` unit (no steps) with a
message; no recorded path → ``unsupported``; a destination failing path
validation → ``invalid``. A moving unit carries status ``ok`` (plain name)
or ``renamed_copy`` (suffixed); a purged unit's ``proposed`` echoes the
original relative path (the purge folder mirrors it; the step's
``dst_root`` is the source of truth).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass

from organize_music.db.files_repo import FileRow
from organize_music.ops.copy_suffix import Claim, assign_suffixes
from organize_music.ops.move import plan_move_params
from organize_music.ops.plan_types import MOVE, PlannedStep, PlannedUnit
from organize_music.paths import InvalidPath, is_case_only, path_key, validate_relative

_MOVING = frozenset({"ok", "renamed_copy"})  # audio statuses that have a move step
_PURGE = "purge"  # the destination root a purged original goes to (PLAN §6.9)


def _folder_of(path: str) -> str:
    """The folder part of a relative path; the library root is ``''``."""
    head, sep, _tail = path.rpartition("/")
    return head if sep else ""


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


@dataclass(frozen=True)
class _FolderFlow:
    leaving: int  # audio units moving from the folder to another folder
    total: int  # every audio file in the folder (batch or not)
    destination: str | None  # the folder the art follows to, or None


def _flows(
    audio_units: Sequence[PlannedUnit],
    counts: Mapping[str, int],
    folders: set[str],
) -> dict[str, _FolderFlow]:
    """One flow per art folder, keyed by the folder's exFAT collision key.

    A case-only rename never counts as audio leaving (or arriving in a
    variant of) a folder; counts are summed over every spelling; the
    destination is the lexicographically smallest raw arrival variant of the
    majority key (a pure function of the input multiset, as in ``copy_suffix``).
    """
    keyed: dict[str, int] = {}
    for folder, n in counts.items():
        key = path_key(folder)
        keyed[key] = keyed.get(key, 0) + n
    by_source: dict[str, list[tuple[str, str]]] = {}
    for unit in audio_units:
        if unit.status not in _MOVING or unit.proposed is None:
            continue
        src, dst = _folder_of(unit.current), _folder_of(unit.proposed)
        src_key, dst_key = path_key(src), path_key(dst)
        if src_key == dst_key:
            continue  # a rename within its own folder: the audio stays there
        by_source.setdefault(src_key, []).append((dst_key, dst))
    flows: dict[str, _FolderFlow] = {}
    for folder in folders:
        key = path_key(folder)
        dests = by_source.get(key, [])
        arrivals: dict[str, int] = {}
        variants: dict[str, set[str]] = {}
        for dst_key, raw in dests:
            arrivals[dst_key] = arrivals.get(dst_key, 0) + 1
            variants.setdefault(dst_key, set()).add(raw)
        destination = None
        if arrivals:
            top_key = sorted(arrivals.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            destination = min(variants[top_key])
        flows[key] = _FolderFlow(len(dests), keyed.get(key, 0), destination)
    return flows


def _empties(flow: _FolderFlow) -> bool:
    """True when the batch leaves no audio in the folder and the art has a destination."""
    return flow.destination is not None and flow.total == flow.leaving


def _stay_message(flow: _FolderFlow) -> str:
    if flow.total == 0:
        return "no audio in this folder; nothing to follow"
    if flow.leaving == 0:
        return f"the batch moves none of the folder's {flow.total} audio"
    return f"the batch leaves {flow.total - flow.leaving} audio in this folder"


@dataclass(frozen=True)
class _Pending:
    file_id: int
    current: str
    dest: str  # the plain destination (destination folder/filename) pre-C5
    purged: bool  # byte-identical art at the destination: goes to the purge


def _stay(row: FileRow, current: str, message: str) -> PlannedUnit:
    return PlannedUnit(row.file_id, "unchanged", current, current, (), message)


def _classify(
    row: FileRow,
    flows: Mapping[str, _FolderFlow],
    identical: Callable[[FileRow, str], bool],
    vacated: set[str],
) -> PlannedUnit | _Pending:
    if row.path is None:
        return PlannedUnit(
            row.file_id,
            "unsupported",
            row.last_path or "",
            None,
            (),
            "file has no recorded path; nothing to move",
        )
    current = row.path
    folder = _folder_of(current)
    if not folder:
        return _stay(row, current, "art at the library root never moves")
    flow = flows[path_key(folder)]
    if not _empties(flow):
        return _stay(row, current, _stay_message(flow))
    dest = f"{flow.destination}/{_basename(current)}"
    try:
        dest = str(validate_relative(dest))
    except InvalidPath as exc:
        return PlannedUnit(row.file_id, "invalid", current, None, (), str(exc))
    vacated.add(path_key(current))  # the art vacates its own path
    if identical(row, dest):
        return _Pending(row.file_id, current, dest, True)
    return _Pending(row.file_id, current, dest, False)


def _finalize(p: _Pending, final: str) -> PlannedUnit:
    if p.purged:
        params = {**plan_move_params(p.current, p.current, str(p.file_id)), "dst_root": _PURGE}
        step = PlannedStep(MOVE, params)
        return PlannedUnit(
            p.file_id,
            "ok",
            p.current,
            p.current,
            (step,),
            "byte-identical art at the destination; the original goes to the purge folder",
        )
    changed = final != p.dest
    status = "renamed_copy" if changed else "ok"
    message = f"target already taken; renamed to {final}" if changed else ""
    step = PlannedStep(MOVE, plan_move_params(p.current, final, str(p.file_id)))
    return PlannedUnit(p.file_id, status, p.current, final, (step,), message)


def plan_art(
    audio_units: Sequence[PlannedUnit],
    folder_audio_counts: Mapping[str, int],
    art_rows: Sequence[FileRow],
    taken_keys: Set[str],
    identical: Callable[[FileRow, str], bool],
) -> list[PlannedUnit]:
    """Plan one unit per art row; the result follows the input order.

    ``audio_units`` is the pattern planner's output for the same batch.
    ``folder_audio_counts`` maps a folder (the folder part of a relative
    path; the root is ``''``) to its audio count, batch or not.
    ``taken_keys`` is the taken exFAT collision-key set (C5); keys the
    batch's moves vacate are subtracted before the claims resolve.
    ``identical`` is consulted only for art that moves (the route implements
    it from the scan's hashes); ``art_rows`` holds rows with ``kind='art'``.
    """
    wanted = {
        _folder_of(row.path) for row in art_rows if row.path is not None and _folder_of(row.path)
    }
    flows = _flows(audio_units, folder_audio_counts, wanted)
    vacated: set[str] = set()
    for unit in audio_units:
        if unit.status in _MOVING and unit.proposed is not None:
            if not is_case_only(unit.current, unit.proposed):
                vacated.add(path_key(unit.current))
    slots: list[PlannedUnit | _Pending] = []
    for row in art_rows:
        slots.append(_classify(row, flows, identical, vacated))
    # A purged unit goes to the purge folder (its suffix result is discarded
    # in ``_finalize``), so it never enters the C5 claim set: it must not win
    # the keeper slot on a vacated destination and force a sibling to -copy-N.
    claims = [
        Claim(p.file_id, p.dest, None, False)
        for p in slots
        if isinstance(p, _Pending) and not p.purged
    ]
    finals = assign_suffixes(claims, taken_keys - vacated) if claims else {}
    return [
        _finalize(p, finals[p.file_id] if not p.purged else p.dest)
        if isinstance(p, _Pending)
        else p
        for p in slots
    ]
