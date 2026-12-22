"""Pure reconciliation of a stat-only walk against the ``files`` rows (PLAN §7).

``diff`` compares the files observed on disk (:class:`DiskEntry`) against the
rows in the ``files`` table (:class:`~organize_music.db.files_repo.FileRow`) and
returns the list of :class:`Action` the ``scan`` job must apply to close the
drift. It is pure: it does no DB writes and no I/O. Audio hashes are supplied
through the injected ``hashes_for`` callable (a :class:`DiskEntry` mapped to its
audio hash or ``None``), so hashing never happens here.

Matching is by ``paths.path_key`` (NFC-normalised, casefolded), so a case-only
rename is the same key. Disk entries sharing a ``path_key`` (case-only or
NFC/NFD variants on a case-sensitive filesystem) collapse to one per key
before pairing, with the dropped twins surfaced through the ``dropped``
out-parameter, so no row takes two actions and no ``discovered`` insert can
collide. The action kinds are ``unchanged``, ``changed``, ``missing``,
``returned``, ``moved_externally`` and ``discovered``. No row and no disk
entry ever takes more than one action.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from organize_music.db.files_repo import FileRow
from organize_music.metadata import AUDIO_EXTS
from organize_music.paths import path_key
from organize_music.scan.dedupe import DroppedEntry, dedupe_by_key

#: Artwork extensions (PLAN §5: ``kind='art'``); anything else is not indexed.
ART_EXTS: frozenset[str] = frozenset({"jpg", "jpeg", "png", "gif", "bmp", "webp"})


@dataclass(frozen=True)
class DiskEntry:
    """One file observed on disk under the library root."""

    path: str  # relative to the library root
    size: int
    mtime_ns: int
    kind: str  # 'audio' | 'art'


@dataclass(frozen=True)
class Action:
    """One reconciliation action the ``scan`` job applies.

    ``file_id`` is the row the action targets (``None`` for ``discovered``);
    ``entry`` is the disk entry that drove the action (``None`` for ``missing``).
    """

    kind: str  # 'unchanged'|'changed'|'missing'|'returned'|'moved_externally'|'discovered'
    file_id: int | None
    entry: DiskEntry | None


def classify_kind(ext: str) -> str | None:
    """Map a lower-case extension to an indexable kind, or ``None``.

    Audio extensions (:data:`~organize_music.metadata.AUDIO_EXTS`) map to
    ``'audio'``; the artwork extensions (:data:`ART_EXTS`) map to ``'art'``;
    anything else is not indexed (``None``).
    """
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in ART_EXTS:
        return "art"
    return None


def _sort_key(action: Action) -> tuple[int, int, str, str]:
    """Canonical order: row-backed actions by ``file_id``, then ``discovered`` by path."""
    if action.file_id is not None:
        return (0, action.file_id, action.kind, "")
    return (1, 0, action.kind, action.entry.path)


def diff(
    disk: Sequence[DiskEntry],
    rows: Sequence[FileRow],
    hashes_for: Callable[[DiskEntry], str | None] | None = None,
    dropped: list[DroppedEntry] | None = None,
) -> list[Action]:
    """Compare ``disk`` against ``rows`` and return the actions to apply.

    Rules (PLAN §7): match by ``path_key``; a present row with the same size and
    mtime is ``unchanged``, a present row that differs is ``changed``; a
    present/changed row whose key is absent on disk is ``missing``; a ``missing``
    row whose key reappears with the same size is ``returned`` (a different size
    is ``changed``). An unmatched disk entry matching exactly one missing-or-
    vanishing row of the same kind by size is ``moved_externally`` (an external
    move keeps the file name, hence the kind, so a cross-kind match is never
    one); with more than one candidate, the audio hash (via ``hashes_for``) must
    single out exactly one. Otherwise the entry is ``discovered``. No row or
    entry takes more than one action.

    Entries sharing a ``path_key`` collapse to one per key before pairing (the
    kept entry is the one whose path exactly matches the row, else the unique
    one matching the row's size and ``mtime_ns``, else the unique one matching
    a ``moved_externally`` candidate, else the first in path-sorted order; ties
    fall back to path-sorted order); the dropped twins are appended to
    ``dropped`` when it is not ``None`` (reason ``path_key taken``).
    """
    rows_by_key: dict[str, FileRow] = {}
    for row in rows:
        if row.path_key is not None:
            rows_by_key[row.path_key] = row
    # Candidate rows for moved_externally: rows whose key is absent on disk and
    # that are not 'gone' (gone rows have a NULL path_key and are skipped).
    # Computed before the collapse: dedupe_by_key keeps one entry per key, so
    # the set of on-disk keys is unchanged by it, and the same list feeds both
    # the twin tie-break and Pass 2.
    disk_keys = {path_key(entry.path) for entry in disk}
    candidates = [row for row in rows if row.path_key is not None and row.path_key not in disk_keys]
    # One entry per path_key: see dedupe_by_key for the winner and for why the
    # dropped twins are reported (a second insert would violate the unique
    # path_key index; two actions on one row would corrupt it).
    disk = dedupe_by_key(disk, rows_by_key, dropped, candidates=candidates)
    entries_by_key = {path_key(entry.path): entry for entry in disk}

    actions: list[Action] = []

    # Pass 1: pair each disk entry with the row sharing its path_key.
    for entry in disk:
        row = rows_by_key.get(path_key(entry.path))
        if row is None:
            continue
        if row.status == "missing":
            kind = "returned" if row.size == entry.size else "changed"
        elif row.size == entry.size and row.mtime_ns == entry.mtime_ns:
            kind = "unchanged"
        else:
            kind = "changed"
        actions.append(Action(kind, row.file_id, entry))

    unmatched = sorted(
        (entry for entry in disk if path_key(entry.path) not in rows_by_key),
        key=lambda e: e.path,
    )

    # Pass 2: match unmatched entries to candidates by size and kind, then by
    # hash. A file moved externally keeps its name, hence its kind, so the
    # size-only match never crosses kinds.
    used: set[int] = set()
    for entry in unmatched:
        by_size = [
            r
            for r in candidates
            if r.size == entry.size and r.kind == entry.kind and r.file_id not in used
        ]
        if len(by_size) == 1:
            actions.append(Action("moved_externally", by_size[0].file_id, entry))
            used.add(by_size[0].file_id)
        elif len(by_size) > 1 and hashes_for is not None:
            entry_hash = hashes_for(entry)
            by_hash = (
                [r for r in by_size if r.audio_hash == entry_hash] if entry_hash is not None else []
            )
            if len(by_hash) == 1:
                actions.append(Action("moved_externally", by_hash[0].file_id, entry))
                used.add(by_hash[0].file_id)
            else:
                actions.append(Action("discovered", None, entry))
        else:
            actions.append(Action("discovered", None, entry))

    # Pass 3: a present/changed row that vanished takes 'missing' unless it was
    # matched as a moved_externally target (which already accounts for it).
    for row in rows:
        if row.path_key is None or row.path_key in entries_by_key:
            continue
        if row.status in ("present", "changed") and row.file_id not in used:
            actions.append(Action("missing", row.file_id, None))

    return sorted(actions, key=_sort_key)
