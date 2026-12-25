"""Duplicate groups over the ``songs`` view (PLAN §9.2/§9.3, issue 8su.8).

Migration 0001's ``songs`` view groups the library's hashed audio files by
``(hash_kind, audio_hash)``; a group with ``copies > 1`` is a duplicate.
``groups`` returns one page of those groups, biggest reclaimable first —
``reclaimable`` is ``total_size - max(size)``, the space a de-duplication
frees by keeping a single copy — then ``audio_hash`` (and ``hash_kind``) for
a deterministic order. Each group's members are the files rows of the group,
ordered by ``path_key``. ``group_count`` and ``summary`` total the same set
without paging. All three are read-only: they commit nothing.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from organize_music.db.files_repo import FileRow

# The page-size cap from PLAN §9.2 (``size`` <= 200); ``limit`` is clamped to it.
_MAX_LIMIT = 200


@dataclass(frozen=True)
class DupGroup:
    """A group of duplicate files sharing ``(hash_kind, audio_hash)``.

    ``reclaimable`` is the space freed by deleting all but one copy
    (``total_size - max(size)``); ``members`` are the group's files rows,
    ordered by ``path_key``.
    """

    hash_kind: str
    audio_hash: str
    copies: int
    total_size: int
    reclaimable: int
    members: tuple[FileRow, ...]


# The duplicate groups of the songs view, with reclaimable = total_size -
# max(size) (the correlated subquery mirrors the view's filter exactly).
# ORDER BY reclaimable DESC, audio_hash, hash_kind: biggest wins first, with a
# deterministic tiebreak (audio_hash alone can still tie across kinds).
_GROUPS = (
    "SELECT s.hash_kind, s.audio_hash, s.copies, s.total_size, "
    "s.total_size - ("
    "SELECT MAX(f.size) FROM files f "
    "WHERE f.hash_kind = s.hash_kind AND f.audio_hash = s.audio_hash "
    "AND f.kind = 'audio' AND f.status <> 'gone' AND f.audio_hash IS NOT NULL"
    ") AS reclaimable "
    "FROM songs s WHERE s.copies > 1 "
    "ORDER BY reclaimable DESC, s.audio_hash, s.hash_kind"
)

# The per-group stats for summary(): copies, total_size and max(size) of the
# duplicate groups (the subquery mirrors the view's filter exactly).
_SUMMARY = (
    "SELECT s.copies, s.total_size, "
    "(SELECT MAX(f.size) FROM files f "
    "WHERE f.hash_kind = s.hash_kind AND f.audio_hash = s.audio_hash "
    "AND f.kind = 'audio' AND f.status <> 'gone' AND f.audio_hash IS NOT NULL"
    ") AS max_size "
    "FROM songs s WHERE s.copies > 1"
)

# The files columns FileRow projects (files_repo's projection), for one group;
# the files_hash index serves the (hash_kind, audio_hash) filter.
_MEMBERS = (
    "SELECT file_id, path, path_key, last_path, status, kind, size, mtime_ns, "
    "ext, row_version, artist, album, title, track_number, audio_hash, "
    "updated_at FROM files "
    "WHERE kind = 'audio' AND status <> 'gone' AND audio_hash IS NOT NULL "
    "AND hash_kind = ? AND audio_hash = ? ORDER BY path_key, file_id"
)


def groups(conn: sqlite3.Connection, offset: int, limit: int) -> list[DupGroup]:
    """Return the page of duplicate groups at ``offset``/``limit``.

    The groups are the ``songs`` view rows with ``copies > 1``, ordered by
    ``reclaimable`` descending then ``audio_hash`` (then ``hash_kind``); each
    group's members are its files rows ordered by ``path_key``. ``limit`` is
    clamped to ``[0, 200]`` (PLAN §9.2) and a negative ``offset`` clamps to 0.
    """
    limit = max(0, min(limit, _MAX_LIMIT))
    offset = max(0, offset)
    rows = conn.execute(_GROUPS + " LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    return [_to_group(conn, row) for row in rows]


def group_count(conn: sqlite3.Connection) -> int:
    """The number of duplicate groups (``songs`` rows with ``copies > 1``)."""
    return int(conn.execute("SELECT COUNT(*) FROM songs WHERE copies > 1").fetchone()[0])


def summary(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """(groups, extra copies, reclaimable bytes) over all duplicate groups.

    ``extra copies`` is ``sum(copies - 1)`` — the redundant copies a
    de-duplication would delete; ``reclaimable`` is the sum of the groups'
    reclaimable bytes.
    """
    rows = conn.execute(_SUMMARY).fetchall()
    extra = sum(row["copies"] - 1 for row in rows)
    reclaimable = sum(row["total_size"] - row["max_size"] for row in rows)
    return len(rows), extra, reclaimable


def _to_group(conn: sqlite3.Connection, row: sqlite3.Row) -> DupGroup:
    """Build the DupGroup: the group row plus its members (a files query)."""
    members = [
        _to_member(r)
        for r in conn.execute(_MEMBERS, (row["hash_kind"], row["audio_hash"])).fetchall()
    ]
    return DupGroup(
        hash_kind=row["hash_kind"],
        audio_hash=row["audio_hash"],
        copies=row["copies"],
        total_size=row["total_size"],
        reclaimable=row["reclaimable"],
        members=tuple(members),
    )


def _to_member(row: sqlite3.Row) -> FileRow:
    """Map a ``files`` row to a :class:`FileRow` (projected columns, by name)."""
    return FileRow(
        file_id=row["file_id"],
        path=row["path"],
        path_key=row["path_key"],
        last_path=row["last_path"],
        status=row["status"],
        kind=row["kind"],
        size=row["size"],
        mtime_ns=row["mtime_ns"],
        ext=row["ext"],
        row_version=row["row_version"],
        artist=row["artist"],
        album=row["album"],
        title=row["title"],
        track_number=row["track_number"],
        audio_hash=row["audio_hash"],
        updated_at=row["updated_at"],
    )
