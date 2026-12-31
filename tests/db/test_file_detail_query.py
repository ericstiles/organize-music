"""Tests for the read-only file detail query (P6-4, organize_music-20b).

``get_file_detail`` is a pure read over the ``files`` table: it returns a
frozen :class:`~organize_music.db.file_detail_query.FileDetail` with every
stored tag and its provenance ``*_src``, the parsed ``raw_tags`` mapping, the
read bookkeeping and the hash, or ``None`` for an id the table does not hold.
"""

import json
import sqlite3
from pathlib import Path

from organize_music.db import migrate
from organize_music.db.file_detail_query import get_file_detail
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord

NOW = "2026-01-01T00:00:00Z"

RAW = json.dumps({"TITLES": ["01 Song", "01 Song (live)"], "ALBUM": "The Album", "year": 1999})


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> sqlite3.Connection:
    """A fresh, migrated library.db with a writer connection."""
    path = tmp_path / "library.db"
    conn = open_conn(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return conn


def record(name: str) -> FileRecord:
    return FileRecord(path=name, size=1024, mtime_ns=1_700, ext="mp3")


def insert_file(conn: sqlite3.Connection, repo: FilesRepo, name: str, **tags: object) -> int:
    """Insert a freshly scanned file, then set the ``tags`` columns on the row."""
    fid = repo.insert_scanned(record(name), "audio", NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def test_returns_all_tag_fields_sources_and_raw_tags(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    fid = insert_file(
        conn,
        repo,
        "artist/album/01 Song.mp3",
        artist="Some Artist",
        artist_src="tag",
        album_artist="Some Artist",
        album_artist_src="tag",
        album="The Album",
        album_src="filename",
        title="01 Song",
        title_src="folder",
        track_number="1",
        track_number_src="tag",
        disc_number="2",
        disc_number_src="tag",
        year="1999",
        year_src="tag",
        genre="Folk",
        genre_src="missing",
        raw_tags=RAW,
        read_error=None,
        duration_seconds=210.5,
        bitrate_kbps=320,
        audio_hash="ab" * 20,
        hash_kind="audio",
    )
    conn.commit()

    detail = get_file_detail(conn, fid)
    assert detail is not None
    assert detail.file_id == fid
    assert detail.path == "artist/album/01 Song.mp3"
    assert detail.last_path == "artist/album/01 Song.mp3"
    assert detail.status == "present"
    assert detail.kind == "audio"
    assert detail.ext == "mp3"
    assert detail.size == 1024
    assert detail.mtime_ns == 1_700
    assert detail.updated_at == NOW
    # All eight tag fields with their provenance sources.
    assert detail.artist == "Some Artist"
    assert detail.artist_src == "tag"
    assert detail.album_artist == "Some Artist"
    assert detail.album_artist_src == "tag"
    assert detail.album == "The Album"
    assert detail.album_src == "filename"
    assert detail.title == "01 Song"
    assert detail.title_src == "folder"
    assert detail.track_number == "1"
    assert detail.track_number_src == "tag"
    assert detail.disc_number == "2"
    assert detail.disc_number_src == "tag"
    assert detail.year == "1999"
    assert detail.year_src == "tag"
    assert detail.genre == "Folk"
    assert detail.genre_src == "missing"
    # Raw tags parsed back from the stored JSON, and the read bookkeeping.
    assert detail.raw_tags == json.loads(RAW)
    assert detail.read_error is None
    assert detail.duration_seconds == 210.5
    assert detail.bitrate_kbps == 320
    assert detail.audio_hash == "ab" * 20
    assert detail.hash_kind == "audio"


def test_unknown_id_returns_none(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    fid = repo.insert_scanned(record("a/b.mp3"), "audio", NOW)
    conn.commit()
    assert get_file_detail(conn, 999) is None
    # The real row still comes back.
    assert get_file_detail(conn, fid) is not None


def test_null_and_invalid_raw_tags_give_empty_mapping(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    null_id = repo.insert_scanned(record("a/null.mp3"), "audio", NOW)
    invalid_id = repo.insert_scanned(record("a/invalid.mp3"), "audio", NOW)
    not_object_id = repo.insert_scanned(record("a/not_object.mp3"), "audio", NOW)
    conn.execute("UPDATE files SET raw_tags = ? WHERE file_id = ?", ("{not json", invalid_id))
    conn.execute("UPDATE files SET raw_tags = ? WHERE file_id = ?", ("[1, 2]", not_object_id))
    conn.commit()

    # NULL (a fresh scan never read raw tags): an empty mapping.
    null_detail = get_file_detail(conn, null_id)
    assert null_detail is not None
    assert null_detail.raw_tags == {}
    # A non-object JSON value: still an empty mapping, not an error.
    invalid_detail = get_file_detail(conn, invalid_id)
    assert invalid_detail is not None
    assert invalid_detail.raw_tags == {}
    # Valid JSON that is not an object (a list): also an empty mapping.
    list_detail = get_file_detail(conn, not_object_id)
    assert list_detail is not None
    assert list_detail.raw_tags == {}
    # The rest of the row still comes through for every shape.
    assert null_detail.path == "a/null.mp3"
    assert invalid_detail.status == "present"
    assert list_detail.kind == "audio"
