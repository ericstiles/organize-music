"""Pure-read query of one ``files`` row for the file detail page (P6-4).

``get_file_detail`` reads every stored tag with its provenance ``*_src``
column, the ``raw_tags`` JSON, the read bookkeeping and the hash of one
``file_id``, and maps the row to a frozen :class:`FileDetail`. ``raw_tags``
is parsed with ``json.loads``: NULL, invalid JSON or a JSON value that is
not an object all map to an empty mapping (the page shows "no raw tags"
instead). A ``file_id`` the ``files`` table does not hold returns ``None``.
The query is a plain ``SELECT``: it writes nothing and holds no lock
(beyond SQLite's own read path), so a read-only HTTP request can issue it
on a ``query_only`` reader.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

__all__ = ["FileDetail", "get_file_detail"]


@dataclass(frozen=True)
class FileDetail:
    """One ``files`` row, everything the detail page renders.

    The eight tag fields each carry their provenance ``*_src`` column; a
    tag value is NULL when it was never read (the page shows a dash).
    ``raw_tags`` is the parsed ``raw_tags`` column (an empty mapping when
    NULL, invalid, or not a JSON object); ``read_error`` is set when the
    file could not be read.
    """

    file_id: int
    path: str | None
    last_path: str
    status: str
    kind: str
    ext: str
    size: int
    mtime_ns: int
    updated_at: str
    artist: str | int | None
    artist_src: str
    album_artist: str | int | None
    album_artist_src: str
    album: str | int | None
    album_src: str
    title: str | int | None
    title_src: str
    track_number: str | int | None
    track_number_src: str
    disc_number: str | int | None
    disc_number_src: str
    year: str | int | None
    year_src: str
    genre: str | int | None
    genre_src: str
    raw_tags: dict[str, object]
    read_error: str | None
    duration_seconds: float | None
    bitrate_kbps: int | None
    audio_hash: str | None
    hash_kind: str | None


# The columns projected, in :class:`FileDetail` field order (the row is read
# by name, so the order only documents the mapping).
_SELECT = (
    "SELECT file_id, path, last_path, status, kind, ext, size, mtime_ns, "
    "updated_at, artist, artist_src, album_artist, album_artist_src, "
    "album, album_src, title, title_src, track_number, track_number_src, "
    "disc_number, disc_number_src, year, year_src, genre, genre_src, "
    "raw_tags, read_error, duration_seconds, bitrate_kbps, "
    "audio_hash, hash_kind FROM files"
)


def get_file_detail(conn: sqlite3.Connection, file_id: int) -> FileDetail | None:
    """The stored detail of ``file_id``, or None when no such row exists.

    A plain ``SELECT ... WHERE file_id = ?`` on the ``files`` table; the
    caller's connection (e.g. a read-only request reader) is left untouched.
    """
    row = conn.execute(_SELECT + " WHERE file_id = ?", (file_id,)).fetchone()
    if row is None:
        return None
    return FileDetail(
        file_id=row["file_id"],
        path=row["path"],
        last_path=row["last_path"],
        status=row["status"],
        kind=row["kind"],
        ext=row["ext"],
        size=row["size"],
        mtime_ns=row["mtime_ns"],
        updated_at=row["updated_at"],
        artist=row["artist"],
        artist_src=row["artist_src"],
        album_artist=row["album_artist"],
        album_artist_src=row["album_artist_src"],
        album=row["album"],
        album_src=row["album_src"],
        title=row["title"],
        title_src=row["title_src"],
        track_number=row["track_number"],
        track_number_src=row["track_number_src"],
        disc_number=row["disc_number"],
        disc_number_src=row["disc_number_src"],
        year=row["year"],
        year_src=row["year_src"],
        genre=row["genre"],
        genre_src=row["genre_src"],
        raw_tags=_parse_raw_tags(row["raw_tags"]),
        read_error=row["read_error"],
        duration_seconds=row["duration_seconds"],
        bitrate_kbps=row["bitrate_kbps"],
        audio_hash=row["audio_hash"],
        hash_kind=row["hash_kind"],
    )


def _parse_raw_tags(raw: str | None) -> dict[str, object]:
    """The ``raw_tags`` column as a mapping.

    An empty mapping when the column is NULL, the JSON is invalid, or the
    JSON value is not an object (a list, a number, ...): the page shows
    "no raw tags" in every case and still answers 200.
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
