"""Tests for the committed-retag row update (PLAN §6.3, issue organize_music-mau.4).

``files_write_retag.update_after_retag`` is the DB half of a committed retag: it
writes ``size``, ``mtime_ns``, ``raw_tags``, the tag fields (source
``'tag'``) and the hash stamp (the same hash, re-stamped with the fresh
size/mtime) and bumps ``row_version`` by one, guarded by the same
compare-and-set as :func:`update_path` (expected ``row_version`` and
``status = 'present'``). It commits nothing: the caller wraps it with the
op state change in one transaction.
"""

import json
import sqlite3
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.files_write import StaleRow
from organize_music.db.files_write_retag import update_after_retag
from organize_music.models import FileRecord

NOW = "2026-03-01T00:00:00Z"
HASH = "deadbeef" * 8  # a 128-bit BLAKE2b hex digest


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> sqlite3.Connection:
    path = tmp_path / "library.db"
    conn = open_conn(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return conn


def insert(conn: sqlite3.Connection, name: str = "a/01 Song.mp3") -> int:
    rec = FileRecord(path=Path(name), size=1024, mtime_ns=1_700, ext="mp3")
    return FilesRepo(conn).insert_scanned(rec, "audio", NOW)


def stamp_hash(conn: sqlite3.Connection, file_id: int) -> None:
    conn.execute(
        "UPDATE files SET audio_hash = ?, hash_kind = 'audio', hash_size = 1024, "
        "hash_mtime_ns = 1700 WHERE file_id = ?",
        (HASH, file_id),
    )
    conn.commit()


FIELDS: dict[str, object] = {
    "artist": "New Artist",
    "album_artist": "New AA",
    "album": "New Album",
    "title": "New Title",
    "track_number": 3,
    "disc_number": 1,
    "year": 2001,
    "genre": "Rock",
}


def call(conn: sqlite3.Connection, file_id: int, version: int = 1) -> None:
    update_after_retag(
        conn,
        file_id,
        version,
        2048,
        2_900,
        json.dumps({"artist": "New Artist", "album": "New Album"}),
        FIELDS,
        NOW,
    )


def fetch(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()


def test_update_after_retag_writes_the_row_and_bumps_version(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    fid = insert(conn)
    stamp_hash(conn, fid)

    call(conn, fid)

    row = fetch(conn, fid)
    assert int(row["size"]) == 2048
    assert int(row["mtime_ns"]) == 2_900
    assert row["raw_tags"] == json.dumps({"artist": "New Artist", "album": "New Album"})
    assert row["artist"] == "New Artist"
    assert row["artist_src"] == "tag"
    assert row["album"] == "New Album"
    assert row["album_src"] == "tag"
    assert row["track_number"] == 3
    assert row["track_number_src"] == "tag"
    assert row["year"] == 2001
    assert row["genre"] == "Rock"
    # The hash stamp: the same hash, re-stamped with the fresh size/mtime.
    assert row["audio_hash"] == HASH
    assert row["hash_kind"] == "audio"
    assert int(row["hash_size"]) == 2048
    assert int(row["hash_mtime_ns"]) == 2_900
    # The path never moves in a retag; the version bumps; the row stays present.
    assert row["path"] == "a/01 Song.mp3"
    assert row["status"] == "present"
    assert int(row["row_version"]) == 2
    assert row["updated_at"] == NOW
    # It commits nothing: a rollback undoes the whole update.
    conn.rollback()
    row = fetch(conn, fid)
    assert int(row["row_version"]) == 1
    assert row["artist"] is None
    assert int(row["hash_size"]) == 1024


def test_update_after_retag_writes_null_for_a_none_field(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    fid = insert(conn)

    update_after_retag(
        conn,
        fid,
        1,
        2048,
        2_900,
        json.dumps({}),
        {"artist": "A", "album": None, "title": "T"},
        NOW,
    )

    row = fetch(conn, fid)
    assert row["album"] is None
    assert row["album_src"] == "tag"
    assert row["artist"] == "A"
    conn.rollback()


def test_update_after_retag_stale_version_raises_and_leaves_row(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    fid = insert(conn)
    stamp_hash(conn, fid)

    with pytest.raises(StaleRow):
        call(conn, fid, version=99)

    row = fetch(conn, fid)
    assert int(row["row_version"]) == 1
    assert row["artist"] is None
    assert row["audio_hash"] == HASH
    conn.rollback()


def test_update_after_retag_refuses_a_non_present_row(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    fid = insert(conn)
    conn.execute("UPDATE files SET status = 'missing' WHERE file_id = ?", (fid,))
    conn.commit()

    with pytest.raises(StaleRow):
        call(conn, fid)

    assert int(fetch(conn, fid)["row_version"]) == 1
    conn.rollback()


def test_update_after_retag_gone_row_raises_stale(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    fid = insert(conn)
    conn.execute(
        "UPDATE files SET status = 'gone', path = NULL, path_key = NULL WHERE file_id = ?",
        (fid,),
    )
    conn.commit()

    with pytest.raises(StaleRow):
        call(conn, fid)

    conn.rollback()
