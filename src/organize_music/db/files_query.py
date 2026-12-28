"""Server-side sort, filter, and paging over the ``files`` table (PLAN §9.5).

A library of 100k rows cannot be handed to a template at once, so the
``/files`` page queries the DB with a whitelisted filter: ``query`` returns
one page of :class:`~organize_music.db.files_repo.FileRow` ordered by a
:class:`SortKey` with a deterministic ``file_id`` tiebreak, and ``count``
returns the number of rows matching the same filter. SQL is built only from
``SortKey`` values and bound parameters; user-supplied values never appear in
the SQL text. ``q`` is a full-text search (issue 6tj.11) applied through
``files_fts``. There is no caching here: the 30 s count cache lives in the
route (P2-11).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from organize_music.db.files_repo import FileRow
from organize_music.db.search import match_expr
from organize_music.paths import path_key

# The page-size cap from PLAN §9.2 (``size`` <= 200); ``limit`` is clamped to it.
_MAX_LIMIT = 200

# The fixed set ``status`` may take (the CHECK constraint on files.status);
# the web layer validates the same set (web/files_page.py).
STATUSES = frozenset({"present", "missing", "changed", "gone"})

# The fixed set of metadata fields ``missing_field`` may name; the filter is
# always the literal 'missing' of the matching ``*_src`` provenance column.
# The web layer validates the same set (web/files_page.py).
MISSING_FIELDS = {
    "artist": "artist_src",
    "album_artist": "album_artist_src",
    "album": "album_src",
    "title": "title_src",
    "track_number": "track_number_src",
    "disc_number": "disc_number_src",
    "year": "year_src",
    "genre": "genre_src",
}


class SortKey(StrEnum):
    """Whitelisted ORDER BY columns of ``files`` (the value is the column)."""

    PATH = "path_key"
    ARTIST = "artist"
    ALBUM = "album"
    TITLE = "title"
    TRACK = "track_number"
    SIZE = "size"
    UPDATED = "updated_at"


@dataclass(frozen=True)
class FileQuery:
    """A whitelisted library filter; invalid values raise ValueError.

    ``status`` and ``missing_field`` are validated against fixed sets at
    construction; ``kind`` is a bound parameter (an unknown kind simply
    matches nothing). ``q`` is a full-text search (whitespace-separated
    tokens, implicit AND) on path, artist, album or title; empty text
    applies no filter.
    """

    sort: SortKey = SortKey.PATH
    descending: bool = False
    status: str | None = None
    ext: str | None = None
    kind: str = "audio"
    missing_field: str | None = None
    folder: str | None = None
    q: str | None = None

    def __post_init__(self) -> None:
        if self.status is not None and self.status not in STATUSES:
            raise ValueError(f"invalid status: {self.status!r}")
        if self.missing_field is not None and self.missing_field not in MISSING_FIELDS:
            raise ValueError(f"invalid missing_field: {self.missing_field!r}")


def query(conn: sqlite3.Connection, fq: FileQuery, offset: int, limit: int) -> list[FileRow]:
    """Return the page of rows matching ``fq`` at ``offset``/``limit``.

    ``limit`` is clamped to ``[0, 200]`` (PLAN §9.2). Rows are ordered by the
    sort key in the given direction, then ``file_id`` ascending, so pages are
    deterministic with ties.
    """
    where, params = _where(fq)
    limit = max(0, min(limit, _MAX_LIMIT))
    rows = conn.execute(
        _SELECT + where + " ORDER BY " + _order_by(fq) + " LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [_to_row(r) for r in rows]


def count(conn: sqlite3.Connection, fq: FileQuery) -> int:
    """The number of rows matching ``fq`` (the unbounded counterpart of query)."""
    where, params = _where(fq)
    return int(conn.execute("SELECT COUNT(*) FROM files" + where, params).fetchone()[0])


def file_ids(conn: sqlite3.Connection, fq: FileQuery) -> list[int]:
    """Every file_id matching ``fq`` (the unbounded id counterpart of query).

    Ordered like ``query`` (sort key, direction, then file_id). Used to
    resolve a selection snapshot from a filter at preview time (P4-3);
    unlike ``query`` there is no 200-row page cap — the caller checks the
    snapshot cap.
    """
    where, params = _where(fq)
    rows = conn.execute(
        "SELECT file_id FROM files" + where + " ORDER BY " + _order_by(fq), params
    ).fetchall()
    return [int(row[0]) for row in rows]


def _order_by(fq: FileQuery) -> str:
    """The ORDER BY clause: the whitelisted column, direction, file_id tiebreak."""
    direction = " DESC" if fq.descending else ""
    return f"{fq.sort.value}{direction}, file_id"


def _where(fq: FileQuery) -> tuple[str, list[object]]:
    """The WHERE clause and its bound parameters for ``fq``.

    ``q`` adds the FTS filter: ``file_id IN (SELECT rowid FROM files_fts
    WHERE files_fts MATCH ?)`` with the quoted-phrase expression from
    :func:`~organize_music.db.search.match_expr` as the bound parameter; an
    empty ``q`` yields no expression and applies no filter.
    """
    clauses = ["kind = ?"]
    params: list[object] = [fq.kind]
    if fq.status is not None:
        clauses.append("status = ?")
        params.append(fq.status)
    if fq.ext is not None:
        clauses.append("ext = ?")
        params.append(fq.ext)
    if fq.missing_field is not None:
        clauses.append(f"{MISSING_FIELDS[fq.missing_field]} = 'missing'")
    if fq.folder is not None:
        clauses.append("path_key LIKE ? ESCAPE '\\'")
        params.append(_folder_pattern(fq.folder))
    if fq.q is not None:
        expr = match_expr(fq.q)
        if expr is not None:
            clauses.append("file_id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?)")
            params.append(expr)
    return " WHERE " + " AND ".join(clauses), params


# Backslash-escape the LIKE wildcards (and the escape character itself) so a
# folder's '%' and '_' match literally (str.translate, not .replace, so the
# no-unsafe-fs-calls guard keeps scanning the tree cleanly).
_LIKE_ESCAPES = str.maketrans({"\\": "\\\\", "%": "\\%", "_": "\\_"})


def _folder_pattern(folder: str) -> str:
    """``folder`` as a prefix LIKE pattern on ``path_key``.

    ``path_key`` is NFC(path).casefold() (paths.path_key), so the folder is
    normalised the same way to match case-insensitively; the escape character,
    '%' and '_' are escaped so they match literally.
    """
    return path_key(folder).translate(_LIKE_ESCAPES) + "%"


# The columns FileRow projects, in dataclass order (so a row maps positionally).
_SELECT = (
    "SELECT file_id, path, path_key, last_path, status, kind, size, mtime_ns, "
    "ext, row_version, artist, album, title, track_number, audio_hash, "
    "updated_at, purged_at FROM files"
)


def _to_row(row: sqlite3.Row) -> FileRow:
    """Map a ``files`` row to a :class:`FileRow` (projected columns, in order)."""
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
        purged_at=row["purged_at"],
    )
