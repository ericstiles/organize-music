"""Choose which disk twin to keep when several share a ``path_key``.

On a case-sensitive filesystem, distinct relative paths that NFC-normalise
and casefold to one ``path_key`` (a case-only difference, or an NFC-vs-NFD
spelling) map to one ``files`` row, so :func:`~organize_music.scan.dedupe.
dedupe_by_key` collapses them to one. When more than one plausible file
shares the key, :func:`pick_winner` ranks the twins so the one that is
really the indexed or externally-moved file wins, not just the first in
path-sorted order (organize_music-k9y).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from organize_music.db.files_repo import FileRow

if TYPE_CHECKING:
    from organize_music.scan.reconcile import DiskEntry

__all__ = ["pick_winner"]


def pick_winner(
    twins: Sequence[DiskEntry],
    row: FileRow | None,
    candidates: Sequence[FileRow] | None,
) -> DiskEntry:
    """Rank a key's path-sorted ``twins`` and return the kept entry.

    The ranking: (1) the entry whose path exactly matches ``row``'s path;
    (2) the unique twin whose size and ``mtime_ns`` match ``row``; (3) with
    no row, the unique twin matching a ``moved_externally`` candidate (a
    vanished row of the same size and kind); (4) the first twin in path-
    sorted order. Any ambiguity (several equally-matching twins) falls back
    to path-sorted order rather than a guess. ``twins`` is in path-sorted
    order; ``row`` is the row for the key (if any) and ``candidates`` the
    caller's ``moved_externally`` candidate rows.
    """
    if row is not None:
        exact = [e for e in twins if e.path == row.path]
        if len(exact) == 1:
            return exact[0]
        matching = [e for e in twins if e.size == row.size and e.mtime_ns == row.mtime_ns]
        if len(matching) == 1:
            return matching[0]
        # Several (or none) twins match the row equally: no guessing, keep the
        # path-sorted first.
        return twins[0]
    if candidates:
        candidate_twins = [
            e for e in twins if any(c.size == e.size and c.kind == e.kind for c in candidates)
        ]
        if len(candidate_twins) == 1:
            return candidate_twins[0]
    # No row and no unambiguous candidate match: path-sorted order (as before).
    return twins[0]
