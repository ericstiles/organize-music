"""The rename-by-pattern preview's planner inputs, read from ``library.db``.

Part 3 of 3 of the rename-by-pattern preview page (organize_music-dnl.14.7,
PLAN §9.3 screen 3): the read-only queries that feed
:func:`~organize_music.web.rename_preview.build_preview` — the snapshot's
track rows, the taken exFAT collision keys (plan C5: the database keys
plus a disk listing of the destination folders), the multi-disc album set
(rule N3), every folder's total audio count (PLAN §6.8), the batch's art
rows and the byte-identical callback. Read-only: the preview writes
nothing but the one scratch draft row (see rename_preview_store).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence, Set
from pathlib import Path, PurePosixPath

from organize_music import naming_vocab, paths
from organize_music.db.files_repo import _SELECT as _FILES_SELECT
from organize_music.db.files_repo import FileRow, _to_row
from organize_music.db.track_rows import TrackRow
from organize_music.models import (
    FIELD_NAMES,
    MISSING,
    Field,
    FileRecord,
    Source,
    TrackMetadata,
)
from organize_music.paths import path_key

# The columns ``load_track_rows`` projects: every ``files`` column the
# ``FileRow`` mapping reads (``_FILES_SELECT``), plus the interpreted
# metadata and raw-read bookkeeping a rebuilt :class:`TrackMetadata` needs.
_TRACK_SELECT = (
    "SELECT file_id, path, path_key, last_path, status, kind, size, mtime_ns, "
    "ext, row_version, artist, album_artist, album, title, track_number, "
    "disc_number, year, genre, raw_tags, read_error, duration_seconds, "
    "bitrate_kbps, audio_hash, updated_at, purged_at FROM files"
)


def _meta(row: sqlite3.Row) -> TrackMetadata:
    """The row's interpreted metadata rebuilt from its stored columns.

    No planner reads the stored values' provenance (only the values and
    ``raw_tags``), so every non-NULL field carries source ``TAG``.
    """
    values = {}
    for name in FIELD_NAMES:
        value = row[name]
        values[name] = MISSING if value is None else Field(value=value, source=Source.TAG)
    return TrackMetadata(
        record=FileRecord(
            path=PurePosixPath(row["path"] or row["last_path"] or ""),
            size=row["size"],
            mtime_ns=row["mtime_ns"],
            ext=row["ext"],
        ),
        **values,
        duration_seconds=row["duration_seconds"],
        bitrate_kbps=row["bitrate_kbps"],
        error=row["read_error"],
        raw_tags=json.loads(row["raw_tags"]) if row["raw_tags"] else {},
    )


def load_track_rows(conn: sqlite3.Connection, file_ids: Sequence[int]) -> list[TrackRow]:
    """The ``files`` rows of ``file_ids`` as TrackRows, in the given order.

    An id with no ``files`` row (deleted since the snapshot) is skipped:
    the snapshot is frozen, but the library may have moved on.
    """
    if not file_ids:
        return []
    marks = ",".join("?" for _ in file_ids)
    found: dict[int, TrackRow] = {}
    for row in conn.execute(_TRACK_SELECT + f" WHERE file_id IN ({marks})", list(file_ids)):
        found[int(row["file_id"])] = TrackRow.from_file(_to_row(row), _meta(row))
    return [found[int(file_id)] for file_id in file_ids if int(file_id) in found]


def folder_of(path: str) -> str:
    """The folder part of a relative path; the library root is ``''``."""
    return path.rpartition("/")[0]


def _proposed_of(
    row: TrackRow, template: str, overrides: Mapping[int, str], multi: frozenset[tuple[str, str]]
) -> str | None:
    """The row's plain pre-C5 destination; None when it cannot be planned."""
    raw = overrides.get(row.file_id)
    try:
        if raw is not None:
            return str(paths.validate_relative(raw))
        return naming_vocab.render_path(template, row.track, row.path or "", multi)
    except (paths.InvalidPath, naming_vocab.InvalidTemplate):
        return None


def _list_folder(keys: Set[str], root: Path, folder: str) -> None:
    """Add the exFAT keys of every file in ``folder`` on disk to ``keys``."""
    directory = root / folder if folder else root
    if not directory.is_dir():
        return
    for path in directory.rglob("*"):
        if path.is_file():
            keys.add(path_key(str(path.relative_to(root))))


def taken_keys(
    conn: sqlite3.Connection,
    root: Path,
    rows: Sequence[TrackRow],
    template: str,
    overrides: Mapping[int, str],
    multi: frozenset[tuple[str, str]],
) -> Set[str]:
    """The taken exFAT collision keys (plan C5): every ``files`` key plus a
    disk listing of the selected rows' destination folders.

    The database keys cover every recorded file; the listing adds files
    the library does not know about. Only the plain pre-C5 destinations
    are listed (a row whose render fails leaves its folder out).
    """
    keys = {key for (key,) in conn.execute("SELECT path_key FROM files WHERE path_key IS NOT NULL")}
    for row in rows:
        proposed = _proposed_of(row, template, overrides, multi)
        if proposed:
            _list_folder(keys, root, folder_of(proposed))
    return keys


def _disc_of(value: str | int | None) -> int:
    """The stored disc number as an int; 0 when absent or unparsable."""
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    match = re.match(r"\s*(\d+)", value)
    return int(match.group(1)) if match else 0


def multi_disc_albums(conn: sqlite3.Connection) -> frozenset[tuple[str, str]]:
    """The multi-disc album keys of every audio row (rule N3).

    An album is multi-disc when any of its rows carries a disc number over
    1; the casefolded key matches :func:`organize_music.naming_vocab.album_key`.
    """
    albums: set[tuple[str, str]] = set()
    rows = conn.execute(
        "SELECT album_artist, artist, album, disc_number FROM files "
        "WHERE kind = 'audio' AND album IS NOT NULL"
    )
    for album_artist, artist, album, disc in rows:
        if _disc_of(disc) <= 1:
            continue
        albums.add(((album_artist or artist or "").casefold(), str(album).casefold()))
    return frozenset(albums)


def folder_audio_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Every folder's total audio count (batch or not), keyed by folder."""
    counts: dict[str, int] = {}
    for (path,) in conn.execute("SELECT path FROM files WHERE kind = 'audio' AND path IS NOT NULL"):
        folder = folder_of(path)
        counts[folder] = counts.get(folder, 0) + 1
    return counts


def art_rows_for(conn: sqlite3.Connection, folders: set[str]) -> list[FileRow]:
    """The ``kind='art'`` rows sitting in the batch's folders."""
    rows = [
        _to_row(row)
        for row in conn.execute(_FILES_SELECT + " WHERE kind = 'art' AND path IS NOT NULL")
    ]
    return [row for row in rows if row.path is not None and folder_of(row.path) in folders]


def identical_for(conn: sqlite3.Connection) -> Callable[[FileRow, str], bool]:
    """Whether the art at a destination is byte-identical to the row's file.

    Implemented from the stored audio hashes: identical when both rows
    carry a non-NULL, equal ``audio_hash``; an unknown destination is not.
    """

    def identical(row: FileRow, dest: str) -> bool:
        if row.audio_hash is None:
            return False
        other = conn.execute(
            "SELECT audio_hash FROM files WHERE path_key = ?", (path_key(dest),)
        ).fetchone()
        return other is not None and other[0] is not None and other[0] == row.audio_hash

    return identical
