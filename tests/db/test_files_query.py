"""Tests for server-side library queries (PLAN §9.5, issue 6tj.10).

``FileQuery`` is a frozen, whitelisted filter (sort key, direction, status,
ext, kind, missing field, folder prefix, q); ``query`` returns one page of
:class:`~organize_music.db.files_repo.FileRow` ordered by the sort key with a
deterministic ``file_id`` tiebreak, and ``count`` returns the number of
matching rows. SQL is built only from ``SortKey`` values and bound
parameters; ``q`` is a full-text search (issue 6tj.11) applied through
``files_fts``, with the expression built by
:func:`organize_music.db.search.match_expr`.
"""

import sqlite3
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.files_query import FileQuery, SortKey, count, query
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord

NOW = "2026-01-01T00:00:00Z"

# Every metadata column that carries a ``*_src`` provenance column.
_MISSING_FIELDS = (
    "artist",
    "album_artist",
    "album",
    "title",
    "track_number",
    "disc_number",
    "year",
    "genre",
)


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


def ids(rows) -> list[int]:
    return [r.file_id for r in rows]


def test_sort_by_each_key_both_directions_deterministic_with_ties(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Four files: every sort key has ties except PATH.
    f1 = insert_file(
        conn,
        repo,
        "a/01.mp3",
        size=100,
        artist="b",
        album="x",
        title="t",
        track_number="1",
        updated_at="2026-01-01T00:00:00Z",
    )
    f2 = insert_file(
        conn,
        repo,
        "a/02.mp3",
        size=200,
        artist="b",
        album="x",
        title="t",
        track_number="2",
        updated_at="2026-01-02T00:00:00Z",
    )
    f3 = insert_file(
        conn,
        repo,
        "a/03.mp3",
        size=200,
        artist="a",
        album="y",
        title="s",
        track_number="2",
        updated_at="2026-01-01T00:00:00Z",
    )
    f4 = insert_file(
        conn,
        repo,
        "a/04.mp3",
        size=100,
        artist="b",
        album="x",
        title="t",
        track_number="1",
        updated_at="2026-01-03T00:00:00Z",
    )
    all_f = [f1, f2, f3, f4]
    cases = (
        (SortKey.PATH, [f1, f2, f3, f4], [f4, f3, f2, f1]),
        (SortKey.ARTIST, [f3, f1, f2, f4], [f1, f2, f4, f3]),
        (SortKey.ALBUM, [f1, f2, f4, f3], [f3, f1, f2, f4]),
        (SortKey.TITLE, [f3, f1, f2, f4], [f1, f2, f4, f3]),
        (SortKey.TRACK, [f1, f4, f2, f3], [f2, f3, f1, f4]),
        (SortKey.SIZE, [f1, f4, f2, f3], [f2, f3, f1, f4]),
        (SortKey.UPDATED, [f1, f3, f2, f4], [f4, f2, f1, f3]),
    )
    for key, want_asc, want_desc in cases:
        for descending, want in ((False, want_asc), (True, want_desc)):
            fq = FileQuery(sort=key, descending=descending)
            page = query(conn, fq, 0, len(all_f))
            assert ids(page) == want, f"sort={key} descending={descending}"
            # A second run returns the identical page (deterministic).
            assert ids(query(conn, fq, 0, len(all_f))) == want


def test_folder_filter_with_percent_in_name_matches_literally(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    a = insert_file(conn, repo, "Album 100%_Deluxe/x.mp3")
    b = insert_file(conn, repo, "Album 100%_Deluxe/sub/y.mp3")
    c = insert_file(conn, repo, "Album 100X_Deluxe/z.mp3")
    d = insert_file(conn, repo, "Other/100%_Deluxe/w.mp3")
    fq = FileQuery(folder="Album 100%_Deluxe")
    page = query(conn, fq, 0, 10)
    # The prefix is a case-insensitive match on path_key, and the '%'
    # and '_' in the folder match literally (they are not wildcards).
    assert set(ids(page)) == {a, b}
    assert count(conn, fq) == 2
    # The non-matching files stay out: neither is a prefix match.
    assert c not in ids(page)
    assert d not in ids(page)


def test_missing_field_artist_returns_rows_with_artist_src_missing(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    f1 = insert_file(conn, repo, "x/1.mp3")  # fresh: artist NULL, artist_src 'missing'
    insert_file(conn, repo, "x/2.mp3", artist="A", artist_src="tag")
    f3 = insert_file(conn, repo, "x/3.mp3", artist="B", artist_src="missing")
    fq = FileQuery(missing_field="artist")
    page = query(conn, fq, 0, 10)
    assert set(ids(page)) == {f1, f3}
    assert count(conn, fq) == 2


def test_missing_field_covers_every_metadata_field(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    f1 = insert_file(conn, repo, "x/1.mp3")
    f2 = insert_file(conn, repo, "x/2.mp3")
    f3 = insert_file(conn, repo, "x/3.mp3")
    for field in _MISSING_FIELDS:
        # f2 has the one field present; f1 and f3 stay 'missing' on every field.
        conn.execute(f"UPDATE files SET {field}_src = 'tag' WHERE file_id = ?", (f2,))
        fq = FileQuery(missing_field=field)
        assert set(ids(query(conn, fq, 0, 10))) == {f1, f3}, field
        assert count(conn, fq) == 2, field
        conn.execute(f"UPDATE files SET {field}_src = 'missing' WHERE file_id = ?", (f2,))


def test_invalid_status_raises_value_error():
    with pytest.raises(ValueError):
        FileQuery(status="bogus")
    for status in ("present", "missing", "changed", "gone"):
        FileQuery(status=status)  # every fixed-set value is accepted


def test_invalid_missing_field_raises_value_error():
    with pytest.raises(ValueError):
        FileQuery(missing_field="bogus")
    for field in _MISSING_FIELDS:
        FileQuery(missing_field=field)  # every fixed-set value is accepted


def test_limit_capped_at_200(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    for i in range(250):
        insert_file(conn, repo, f"{i:03d}.mp3")
    fq = FileQuery()
    first = query(conn, fq, 0, 500)
    assert len(first) == 200  # capped, not 250 or unlimited
    assert [r.path for r in first[0:3]] == ["000.mp3", "001.mp3", "002.mp3"]
    rest = query(conn, fq, 200, 500)
    assert len(rest) == 50
    assert [r.path for r in rest] == [f"{i:03d}.mp3" for i in range(200, 250)]
    assert count(conn, fq) == 250


def test_negative_limit_returns_no_rows(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "a.mp3")
    assert query(conn, FileQuery(), 0, -5) == []


def test_count_reflects_the_filter_intersection(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "x/one.mp3", title="One", title_src="tag")
    f2 = insert_file(conn, repo, "x/two.flac", ext="flac")
    insert_file(conn, repo, "y/three.mp3", status="missing")
    f4 = insert_file(conn, repo, "cover.jpg", kind="art", ext="jpg")
    assert count(conn, FileQuery()) == 3  # the default kind is 'audio'
    assert count(conn, FileQuery(kind="art")) == 1
    assert set(ids(query(conn, FileQuery(kind="art"), 0, 10))) == {f4}
    assert count(conn, FileQuery(status="missing")) == 1
    assert count(conn, FileQuery(ext="flac")) == 1
    assert count(conn, FileQuery(status="missing", ext="flac")) == 0
    assert count(conn, FileQuery(missing_field="title")) == 2  # f1 has a title
    assert count(conn, FileQuery(folder="x")) == 2
    # f1 has a title and is mp3, f2 is flac and title-missing, f3 is missing.
    assert (
        count(conn, FileQuery(status="present", ext="mp3", folder="x", missing_field="title")) == 0
    )
    combined = FileQuery(status="present", ext="flac", folder="x", missing_field="title")
    assert count(conn, combined) == 1
    assert set(ids(query(conn, combined, 0, 10))) == {f2}


def test_unknown_kind_matches_nothing(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "a.mp3")
    assert query(conn, FileQuery(kind="bogus"), 0, 10) == []
    assert count(conn, FileQuery(kind="bogus")) == 0


def test_q_is_a_full_text_search(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    a = insert_file(conn, repo, "a.mp3", artist="Carbon Leaf", artist_src="tag")
    insert_file(conn, repo, "b.mp3")
    with_q = FileQuery(q="carbon")
    no_q = FileQuery()
    # q now filters: only the row whose indexed text contains the token.
    assert set(ids(query(conn, with_q, 0, 10))) == {a}
    assert count(conn, with_q) == 1
    assert count(conn, no_q) == 2
    # Empty q applies no filter at all.
    assert count(conn, FileQuery(q="")) == 2


def test_pagination_pages_are_consistent(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    for i in range(1, 6):
        insert_file(conn, repo, f"p/{i:02d}.mp3")
    fq = FileQuery()
    page1 = query(conn, fq, 0, 2)
    page2 = query(conn, fq, 2, 2)
    page3 = query(conn, fq, 4, 2)
    assert [len(p) for p in (page1, page2, page3)] == [2, 2, 1]
    seen: list[int] = []
    for page in (page1, page2, page3):
        assert not (set(ids(page)) & set(seen))  # no duplicates across pages
        seen.extend(ids(page))
    assert len(seen) == count(conn, fq) == 5
    assert query(conn, fq, 7, 2) == []  # past the end


def test_file_query_is_frozen():
    fq = FileQuery()
    with pytest.raises(FrozenInstanceError):
        fq.sort = SortKey.SIZE  # type: ignore[misc]
