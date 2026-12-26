"""Tests for the multi-disc album query (plan C6 rule N3, issue dnl.2).

``albums_query.multi_disc_albums`` returns the album keys (the
``naming_vocab.album_key`` semantics: album artist falling back to artist,
album, both casefolded) of every present audio row that signals a multi-disc
album: ``disc_number >= 2`` or a raw-tags disc total > 1
(``naming_vocab.totals``). A gone/missing row and art never signal, so the
planner can look any rendered track's key up in the set and give disc 1 the
disc prefix even when its own tags carry no total.
"""

import json
import sqlite3
from pathlib import Path

from organize_music.db import migrate
from organize_music.db.albums_query import album_key, multi_disc_albums
from organize_music.db.files_repo import FilesRepo
from organize_music.models import MISSING, Field, FileRecord, Source, TrackMetadata
from organize_music.naming_vocab import album_key as vocab_album_key

NOW = "2026-01-01T00:00:00Z"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> sqlite3.Connection:
    """A fresh, migrated library.db (version 1) with a writer connection."""
    path = tmp_path / "library.db"
    conn = open_conn(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return conn


def record(name: str, **overrides: object) -> FileRecord:
    vals: dict[str, object] = {"path": name, "size": 1024, "mtime_ns": 1_700, "ext": "mp3"}
    vals.update(overrides)
    return FileRecord(**vals)


def insert_file(conn: sqlite3.Connection, repo: FilesRepo, name: str, **tags: object) -> int:
    """Insert a freshly scanned file, then set the ``tags`` columns on the row."""
    kind = str(tags.pop("kind", "audio"))
    fid = repo.insert_scanned(record(name), kind, NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def mark_missing(conn: sqlite3.Connection, fid: int) -> None:
    conn.execute("UPDATE files SET status = 'missing' WHERE file_id = ?", (fid,))


def mark_gone(conn: sqlite3.Connection, fid: int) -> None:
    """Mark a file gone (the CHECK constraints require NULL path and path_key)."""
    conn.execute(
        "UPDATE files SET status = 'gone', path = NULL, path_key = NULL WHERE file_id = ?", (fid,)
    )


def tpos(value: str) -> str:
    """A raw_tags JSON column carrying one disc total tag."""
    return json.dumps({"TPOS": value})


def keys_for(*tracks: TrackMetadata) -> frozenset[tuple[str, str]]:
    return frozenset(vocab_album_key(t) for t in tracks)


def _track_meta(artist=None, album_artist=None, album=None) -> TrackMetadata:
    def field(value) -> Field:
        return MISSING if value is None else Field(value=value, source=Source.TAG)

    return TrackMetadata(
        record=FileRecord(path=Path("x.mp3"), size=1, mtime_ns=1, ext="mp3"),
        artist=field(artist),
        album_artist=field(album_artist),
        album=field(album),
        title=MISSING,
        track_number=MISSING,
        disc_number=MISSING,
        year=MISSING,
        genre=MISSING,
        duration_seconds=None,
        bitrate_kbps=None,
        error=None,
        raw_tags={},
    )


# ------------------------------------------------------------- the issue list


def test_disc_one_untagged_plus_disc_two_is_multi_disc(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Disc 1 carries no disc total at all (untagged); disc 2 is present.
    insert_file(
        conn, repo, "d/a-1.mp3", artist="Band", album="Double", disc_number=1, raw_tags=None
    )
    insert_file(
        conn, repo, "d/b-2.mp3", artist="Band", album="Double", disc_number=2, raw_tags=None
    )
    assert multi_disc_albums(conn) == {("band", "double")}


def test_tpos_slash_two_is_multi_disc(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # TPOS '1/2' alone (disc 1, total 2) makes the album multi-disc.
    insert_file(
        conn, repo, "a/solo.mp3", artist="Solo", album="X", disc_number=1, raw_tags=tpos("1/2")
    )
    assert multi_disc_albums(conn) == {("solo", "x")}


def test_tpos_slash_one_is_not_multi_disc(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # TPOS '1/1' is a single-disc total: not multi-disc.
    insert_file(
        conn, repo, "a/solo.mp3", artist="Solo", album="X", disc_number=1, raw_tags=tpos("1/1")
    )
    assert multi_disc_albums(conn) == frozenset()


def test_m4a_disk_tuple_is_multi_disc(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # The m4a 'disk' atom keeps a '(1, 2)' tuple: disc total 2 -> multi-disc.
    insert_file(
        conn,
        repo,
        "m/track.m4a",
        ext="m4a",
        artist="DJ",
        album="Set",
        disc_number=1,
        raw_tags=json.dumps({"disk": "(1, 2)"}),
    )
    assert multi_disc_albums(conn) == {("dj", "set")}


def test_case_differences_in_album_name_match(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # The same album spelled with different case is one key.
    insert_file(conn, repo, "c/one.mp3", artist="The Band", album="Album One", disc_number=2)
    insert_file(conn, repo, "c/two.mp3", artist="the band", album="ALBUM ONE", disc_number=1)
    assert multi_disc_albums(conn) == {("the band", "album one")}


# ------------------------------------------------------- status and kind scope


def test_gone_row_does_not_signal(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "g/a.mp3", artist="Gone", album="G", disc_number=1)
    gone = insert_file(conn, repo, "g/b.mp3", artist="Gone", album="G", disc_number=2)
    mark_gone(conn, gone)
    assert multi_disc_albums(conn) == frozenset()


def test_missing_row_does_not_signal(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "m/a.mp3", artist="Miss", album="M", disc_number=1)
    missing = insert_file(conn, repo, "m/b.mp3", artist="Miss", album="M", disc_number=2)
    mark_missing(conn, missing)
    assert multi_disc_albums(conn) == frozenset()


def test_art_row_does_not_signal(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "a/a.mp3", artist="Art", album="A", disc_number=1)
    insert_file(conn, repo, "a/cover.jpg", kind="art", ext="jpg", disc_number=2)
    assert multi_disc_albums(conn) == frozenset()


# ------------------------------------------------------------- key semantics


def test_album_artist_preferred_over_artist(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(
        conn,
        repo,
        "x/a.mp3",
        artist="Featuring",
        album_artist="Main",
        album="M",
        disc_number=2,
    )
    assert multi_disc_albums(conn) == {("main", "m")}


def test_artist_used_when_album_artist_empty(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "y/a.mp3", artist="Artist", album_artist=None, album="A", disc_number=2)
    assert multi_disc_albums(conn) == {("artist", "a")}


def test_missing_names_become_empty_key(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # No artist/album at all, but disc 2: the key is the empty pair.
    insert_file(conn, repo, "z/a.mp3", artist=None, album_artist=None, album=None, disc_number=2)
    assert multi_disc_albums(conn) == {("", "")}


def test_whitespace_only_values_are_missing(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Whitespace-only values strip to nothing and fall through like missing.
    insert_file(
        conn,
        repo,
        "w/a.mp3",
        artist="   ",
        album_artist=" ",
        album="  ",
        disc_number=2,
    )
    assert multi_disc_albums(conn) == {("", "")}


def test_album_key_matches_naming_vocab_semantics():
    # The key computed from stored columns must equal naming_vocab.album_key
    # for the same values (strip -> or-fallback -> casefold).
    cases = [
        (None, None, None),
        ("Main Artist", "Feat Artist", "A"),
        (None, "Artist", "B"),
        ("   ", "Artist", "B"),  # whitespace-only album artist falls back
        ("MAIN", "x", "  Album  "),  # case and surrounding whitespace
        ("AC/DC", None, "Back In Black"),
        ("A", "b", None),
    ]
    for album_artist, artist, album in cases:
        track = _track_meta(artist=artist, album_artist=album_artist, album=album)
        assert album_key(album_artist, artist, album) == vocab_album_key(track)


def test_single_disc_albums_absent_and_multi_present(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Two single-disc albums and one multi-disc album in one library.
    insert_file(conn, repo, "s/one.mp3", artist="Single", album="One", disc_number=1)
    insert_file(conn, repo, "s/two.mp3", artist="Single", album="Two", disc_number=1)
    insert_file(conn, repo, "d/one.mp3", artist="Double", album="D", disc_number=1)
    insert_file(conn, repo, "d/two.mp3", artist="Double", album="D", disc_number=3)
    assert multi_disc_albums(conn) == {("double", "d")}


def test_string_disc_number_counts(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # A stored disc number as text ('2') still signals multi-disc.
    insert_file(conn, repo, "t/a.mp3", artist="T", album="T", disc_number="2")
    assert multi_disc_albums(conn) == {("t", "t")}


def test_zero_disc_is_not_multi_disc(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # disc_number 0 is not a disc >= 2 (and has no total) -> single disc.
    insert_file(conn, repo, "z/a.mp3", artist="Z", album="Z", disc_number=0)
    assert multi_disc_albums(conn) == frozenset()


# ------------------------------------------------------------------- shapes


def test_returns_frozenset_of_string_tuples(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "f/a.mp3", artist="F", album="F", disc_number=2)
    result = multi_disc_albums(conn)
    assert isinstance(result, frozenset)
    assert all(isinstance(k, tuple) and len(k) == 2 for k in result)
    assert all(isinstance(part, str) for k in result for part in k)


def test_invalid_raw_tags_json_is_ignored(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # A corrupt raw_tags column, or one holding a non-dict JSON value, never
    # signals a disc total: both rows stay single-disc.
    insert_file(conn, repo, "i/a.mp3", artist="I", album="I", disc_number=1, raw_tags="{not json")
    insert_file(
        conn, repo, "i/b.mp3", artist="I", album="J", disc_number=1, raw_tags=json.dumps(["1/2"])
    )
    assert multi_disc_albums(conn) == frozenset()


def test_empty_library(tmp_path: Path):
    conn = migrated(tmp_path)
    assert multi_disc_albums(conn) == frozenset()


def test_no_disc_number_and_no_tags_is_single_disc(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # No disc tag at all (disc_number NULL, no raw tags): a single-disc file.
    insert_file(conn, repo, "n/a.mp3", artist="N", album="N")
    assert multi_disc_albums(conn) == frozenset()


def test_read_only_does_not_commit(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    conn.execute("BEGIN")
    insert_file(conn, repo, "r/a.mp3", artist="R", album="R", disc_number=2)
    multi_disc_albums(conn)  # read-only: no commit of the open transaction
    assert conn.in_transaction is True
    conn.execute("ROLLBACK")
    assert repo.count() == 0
