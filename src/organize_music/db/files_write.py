"""Compare-and-set write over the ``files`` table of library.db (PLAN §6.2).

The committed move updates its row in one statement: ``path``, ``path_key``,
``last_path``, ``size``, ``mtime_ns`` and ``updated_at`` are written and
``row_version`` is bumped by one, but only when the row's ``row_version`` still
matches the caller's expectation and the row is still ``'present'``. That
``WHERE file_id = ? AND row_version = ? AND status = 'present'`` guard is the
compare-and-set: nobody may have changed the row since the precondition was read.

A guard mismatch (stale version, or a non-``'present'`` row) leaves the row
untouched and raises :class:`StaleRow`; a ``path_key`` that collides with
another row's (the exFAT case-insensitive unique index) raises :class:`PathTaken`.
With ``parked=True`` (a committed purge move, PLAN §6.9) the row is parked in
the purge folder instead: the ``'gone'`` shape with ``last_path`` and
``purged_at`` set. ``update_path`` commits nothing: the caller wraps it with
the op state change in one transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from organize_music.paths import path_key


class StaleRow(Exception):
    """The row's ``row_version`` no longer matches, or it is not ``'present'``.

    The compare-and-set guard matched nothing, so the row is left unchanged.
    """


class PathTaken(Exception):
    """The new ``path_key`` already belongs to another row.

    The exFAT collision index rejects the update, so the row is left unchanged.
    """


def update_path(
    conn: sqlite3.Connection,
    file_id: int,
    expect_row_version: int,
    new_path: str,
    size: int,
    mtime_ns: int,
    now: str,
    *,
    parked: bool = False,
) -> None:
    """Move ``file_id``'s row to ``new_path``, guarded by the expected version.
    Writes ``path``, ``path_key`` (``paths.path_key`` of ``new_path``),
    ``last_path``, ``size``, ``mtime_ns`` and ``updated_at``, and bumps
    ``row_version`` by one, but only when the current ``row_version`` equals
    ``expect_row_version`` and ``status`` is ``'present'``. With ``parked``
    (a purge move) the row is parked instead: status ``'gone'``, ``path`` and
    ``path_key`` NULL (the row yields the library's collision key, I1),
    ``last_path`` ``new_path``, ``purged_at`` set. Raises :class:`StaleRow`
    when nothing matched and :class:`PathTaken` on a ``path_key`` collision.
    Does not commit.
    """
    if parked:
        cur = conn.execute(
            "UPDATE files SET status = 'gone', path = NULL, path_key = NULL, "
            "last_path = ?, size = ?, mtime_ns = ?, purged_at = ?, row_version = "
            "row_version + 1, updated_at = ? WHERE file_id = ? AND row_version = ? "
            "AND status = 'present'",
            (new_path, size, mtime_ns, now, now, file_id, expect_row_version),
        )
    else:
        key = path_key(new_path)
        try:
            cur = conn.execute(
                "UPDATE files SET path = ?, path_key = ?, last_path = ?, size = ?, "
                "mtime_ns = ?, row_version = row_version + 1, updated_at = ? WHERE "
                "file_id = ? AND row_version = ? AND status = 'present'",
                (new_path, key, new_path, size, mtime_ns, now, file_id, expect_row_version),
            )
        except sqlite3.IntegrityError as exc:
            raise PathTaken(f"path_key for {new_path!r} is already taken") from exc
    if cur.rowcount == 0:
        raise StaleRow(f"file {file_id} not updatable at row_version {expect_row_version}")


# The eight tag-field columns (and their ``_src`` columns) a committed retag
# writes with source ``'tag'`` (PLAN §6.3).
_TAG_FIELDS = (
    "artist",
    "album_artist",
    "album",
    "title",
    "track_number",
    "disc_number",
    "year",
    "genre",
)


def update_after_retag(
    conn: sqlite3.Connection,
    file_id: int,
    expect_row_version: int,
    size: int,
    mtime_ns: int,
    raw_tags_json: str,
    fields: Mapping[str, object],
    now: str,
) -> None:
    """Commit a retag's row update, guarded by the expected version.

    Writes ``size``, ``mtime_ns``, ``raw_tags``, every :data:`_TAG_FIELDS`
    column from ``fields`` (each with its ``_src`` set to ``'tag'``) and
    re-stamps the hash -- the same ``audio_hash``, with ``hash_size`` and
    ``hash_mtime_ns`` set to the fresh size/mtime -- and bumps
    ``row_version`` by one, but only when the current ``row_version`` equals
    ``expect_row_version`` and ``status`` is ``'present'`` (the same
    compare-and-set as :func:`update_path`). Raises :class:`StaleRow` when
    nothing matched. Does not commit.
    """
    sets = ["size = ?", "mtime_ns = ?", "raw_tags = ?", "hash_size = ?", "hash_mtime_ns = ?"]
    args: list[object] = [size, mtime_ns, raw_tags_json, size, mtime_ns]
    for col in _TAG_FIELDS:
        sets.append(f"{col} = ?, {col}_src = ?")
        args.extend([fields.get(col), "tag"])
    args.extend([now, file_id, expect_row_version])
    cur = conn.execute(
        "UPDATE files SET " + ", ".join(sets) + ", row_version = row_version + 1, updated_at = ? "
        "WHERE file_id = ? AND row_version = ? AND status = 'present'",
        tuple(args),
    )
    if cur.rowcount == 0:
        raise StaleRow(f"file {file_id} not updatable at row_version {expect_row_version}")
