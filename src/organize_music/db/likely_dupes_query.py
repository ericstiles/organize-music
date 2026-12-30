"""Likely-duplicate (fingerprint) groups over the ``files`` table (hpg.9).

Complements :mod:`organize_music.db.dupes_query` (exact-hash duplicates, the
``songs`` view). This selects the library's fingerprinted ``files`` rows and
hands them to the pure ``likely_groups`` (hpg.7), which clusters similar
Chromaprint fingerprints with a duration gate. The result carries the groups, a
summary (group count, member count, advisory reclaimable estimate) and a
``file_id -> path`` map for display and linking.

Read-only: the query commits nothing and never moves, renames or quarantines a
file. Fingerprint matches are advisory (a human reviews them); acting on a
keeper is a Phase 9 concern (cpc). For a large library only rows with a
non-NULL fingerprint are fetched (a ``files`` index on ``fingerprint`` is a
follow-up if that scan is slow).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from organize_music.fingerprint.grouping import FingerprintRow, LikelyGroup, likely_groups

__all__ = ["LikelyDupes", "likely_dupes"]

# The fingerprinted audio files: kind 'audio', not gone, with a stored
# fingerprint. Only these can be clustered (a NULL fingerprint has nothing to
# compare). Ordered by file_id so the grouping input is deterministic.
_SELECT = (
    "SELECT file_id, path, path_key, size, ext, duration_seconds, bitrate_kbps, "
    "fingerprint FROM files "
    "WHERE kind = 'audio' AND status <> 'gone' AND fingerprint IS NOT NULL "
    "ORDER BY file_id"
)


@dataclass(frozen=True)
class LikelyDupes:
    """The library's likely-duplicate groups, with their display data.

    ``groups`` are the clusters from ``likely_groups`` (hpg.7); ``paths`` maps
    each group member's ``file_id`` to its ``path`` (for display and linking);
    ``group_count`` and ``member_count`` total the same set; ``reclaimable`` is
    the advisory estimate of the bytes freed if a human kept only each group's
    keeper (``sum(sizes) - keeper_size``, summed over the groups).
    """

    groups: tuple[LikelyGroup, ...]
    paths: dict[int, str | None]
    group_count: int
    member_count: int
    reclaimable: int


def _to_row(row: sqlite3.Row) -> FingerprintRow:
    """Map a fetched ``files`` row to a :class:`FingerprintRow` (grouping input).

    ``path`` is not part of the pure grouping input (it is carried separately in
    :attr:`LikelyDupes.paths` for display), so it is dropped here.
    """
    return FingerprintRow(
        file_id=row["file_id"],
        path_key=row["path_key"],
        fingerprint=row["fingerprint"],
        duration_seconds=row["duration_seconds"],
        ext=row["ext"],
        bitrate_kbps=row["bitrate_kbps"],
        size=row["size"],
    )


def _reclaimable(groups: list[LikelyGroup]) -> int:
    """Advisory bytes freed if a human kept only each group's keeper."""
    total = 0
    for group in groups:
        by_id = {m.file_id: m for m in group.members}
        keeper = by_id[group.keeper]
        total += sum(m.size for m in group.members) - keeper.size
    return total


def likely_dupes(conn: sqlite3.Connection) -> LikelyDupes:
    """Cluster the library's fingerprinted files into likely-duplicate groups.

    Fetches every fingerprinted audio row, groups it with the pure
    ``likely_groups`` (hpg.7), and returns the groups plus a summary (group
    count, member count, reclaimable estimate) and the ``file_id -> path`` map
    of the group members. Read-only: it commits nothing and never moves, renames
    or quarantines a file (fingerprint matches are advisory only). A database
    with no fingerprint groups returns zero groups and an empty summary.
    """
    fetched = conn.execute(_SELECT).fetchall()
    rows = [_to_row(r) for r in fetched]
    path_by_id = {r["file_id"]: r["path"] for r in fetched}
    groups = likely_groups(rows)
    paths = {m.file_id: path_by_id[m.file_id] for g in groups for m in g.members}
    member_count = sum(len(g.members) for g in groups)
    return LikelyDupes(
        groups=tuple(groups),
        paths=paths,
        group_count=len(groups),
        member_count=member_count,
        reclaimable=_reclaimable(groups),
    )
