"""The committed retag's row update (PLAN §6.3, issue organize_music-mau.4).

``update_after_retag`` is the DB half of a committed retag: it writes
``size``, ``mtime_ns``, ``raw_tags``, every tag field (each with its
``_src`` set to ``'tag'``) and re-stamps the hash -- the same
``audio_hash``, with ``hash_size`` and ``hash_mtime_ns`` set to the fresh
size/mtime -- and bumps ``row_version`` by one, but only when the current
``row_version`` equals ``expect_row_version`` and ``status`` is still
``'present'`` (the same compare-and-set as :func:`files_write.update_path`).
A guard mismatch leaves the row untouched and raises :class:`StaleRow`. It
commits nothing: the caller wraps it with the op state change in one
transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from organize_music.db.files_write import StaleRow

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
    compare-and-set as :func:`files_write.update_path`). Raises
    :class:`StaleRow` when nothing matched. Does not commit.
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
