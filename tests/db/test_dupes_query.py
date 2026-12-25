"""Tests for the duplicate groups query (PLAN §9.2/§9.3, issue 8su.8).

``dupes_query.groups`` pages the duplicate groups of the ``songs`` view
(``copies > 1``) ordered by reclaimable bytes descending
(``total_size - max(size)``) with ``audio_hash`` as the tiebreak; each group's
members are the files rows of the group, ordered by ``path_key``. Groups never
mix ``hash_kind``; ``'gone'`` rows and art never appear. ``group_count`` and
``summary`` total the same set without paging.
"""

import sqlite3
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.dupes_query import DupGroup, group_count, groups, summary
from organize_music.db.files_repo import FileRow, FilesRepo
from organize_music.models import FileRecord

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


def mark_gone(conn: sqlite3.Connection, fid: int) -> None:
    """Mark a file gone (the CHECK constraints require NULL path and path_key)."""
    conn.execute(
        "UPDATE files SET status = 'gone', path = NULL, path_key = NULL WHERE file_id = ?", (fid,)
    )


def hashes(page: list[DupGroup]) -> list[str]:
    return [g.audio_hash for g in page]


def test_two_groups_ordered_by_reclaimable(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    b1 = insert_file(conn, repo, "b/one.mp3", size=1000, audio_hash="hB", hash_kind="audio")
    b2 = insert_file(conn, repo, "b/two.mp3", size=1500, audio_hash="hB", hash_kind="audio")
    a1 = insert_file(conn, repo, "a/one.mp3", size=100, audio_hash="hA", hash_kind="audio")
    a2 = insert_file(conn, repo, "a/two.mp3", size=200, audio_hash="hA", hash_kind="audio")
    a3 = insert_file(conn, repo, "a/three.mp3", size=300, audio_hash="hA", hash_kind="audio")
    insert_file(conn, repo, "u/unique.mp3", size=5000, audio_hash="hU", hash_kind="audio")

    page = groups(conn, 0, 10)
    # Biggest reclaimable first: hB (2500 - 1500) before hA (600 - 300).
    assert hashes(page) == ["hB", "hA"]
    big, small = page
    assert big.hash_kind == small.hash_kind == "audio"
    assert (big.copies, big.total_size, big.reclaimable) == (2, 2500, 1000)
    assert (small.copies, small.total_size, small.reclaimable) == (3, 600, 300)
    assert sorted(m.file_id for m in big.members) == [b1, b2]
    assert sorted(m.file_id for m in small.members) == [a1, a2, a3]
    # The single-copy file never appears in any group or in the count.
    assert group_count(conn) == 2


def test_groups_never_mix_hash_kind(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    a1 = insert_file(conn, repo, "x/one.mp3", size=100, audio_hash="hX", hash_kind="audio")
    a2 = insert_file(conn, repo, "x/two.mp3", size=200, audio_hash="hX", hash_kind="audio")
    # Same hash value but hashed whole-file: a different (singleton) group, never
    # mixed into the audio-payload group even though the hash string matches.
    a3 = insert_file(conn, repo, "x/three.mp3", size=999, audio_hash="hX", hash_kind="file")

    page = groups(conn, 0, 10)
    assert len(page) == 1
    g = page[0]
    assert (g.hash_kind, g.audio_hash, g.copies) == ("audio", "hX", 2)
    assert sorted(m.file_id for m in g.members) == [a1, a2]
    # The whole-file copy is not a member: it lives in the (singleton) file group.
    assert a3 not in [m.file_id for m in g.members]


def test_same_hash_across_kinds_is_two_groups_not_one(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Two payload-hashed and two whole-file-hashed copies, same hash value:
    # that is two duplicate groups, each homogeneous in hash_kind.
    for name, hkind, size in (
        ("x/a1.mp3", "audio", 100),
        ("x/a2.mp3", "audio", 200),
        ("x/f1.mp3", "file", 300),
        ("x/f2.mp3", "file", 400),
    ):
        insert_file(conn, repo, name, size=size, audio_hash="hX", hash_kind=hkind)
    page = groups(conn, 0, 10)
    assert len(page) == 2
    by_kind = {g.hash_kind: g for g in page}
    # audio group: 100+200=300 total, max 200 -> reclaimable 100.
    assert (by_kind["audio"].total_size, by_kind["audio"].reclaimable) == (300, 100)
    # file group: 300+400=700 total, max 400 -> reclaimable 300.
    assert (by_kind["file"].total_size, by_kind["file"].reclaimable) == (700, 300)
    # Biggest reclaimable first: the file group (300) precedes the audio group (100).
    assert [g.hash_kind for g in page] == ["file", "audio"]
    for g in page:
        assert len(g.members) == g.copies


def test_gone_rows_excluded(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    g1 = insert_file(conn, repo, "g/one.mp3", size=100, audio_hash="hG", hash_kind="audio")
    g2 = insert_file(conn, repo, "g/two.mp3", size=200, audio_hash="hG", hash_kind="audio")
    gone = insert_file(conn, repo, "g/three.mp3", size=300, audio_hash="hG", hash_kind="audio")
    mark_gone(conn, gone)

    page = groups(conn, 0, 10)
    assert len(page) == 1
    g = page[0]
    assert (g.copies, g.total_size, g.reclaimable) == (2, 300, 100)
    assert [m.file_id for m in g.members] == [g1, g2]  # the gone row is out
    assert group_count(conn) == 1


def test_paging(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Five duplicate groups with distinct reclaimables: 500, 400, 300, 200, 100.
    for i, (s, r) in enumerate(((500, 1), (400, 2), (300, 3), (200, 4), (100, 5)), start=1):
        h = f"h{i:02d}"
        insert_file(conn, repo, f"p{i:02d}/one.mp3", size=s, audio_hash=h, hash_kind="audio")
        insert_file(conn, repo, f"p{i:02d}/two.mp3", size=s + r, audio_hash=h, hash_kind="audio")
    assert group_count(conn) == 5

    p1 = groups(conn, 0, 2)
    p2 = groups(conn, 2, 2)
    p3 = groups(conn, 4, 2)
    p4 = groups(conn, 6, 2)
    assert hashes(p1) == ["h01", "h02"]
    assert hashes(p2) == ["h03", "h04"]
    assert hashes(p3) == ["h05"]
    assert p4 == []  # past the end
    seen = [g.audio_hash for g in [*p1, *p2, *p3]]
    assert len(seen) == len(set(seen)) == 5  # no duplicates across pages


def test_equal_reclaimable_ties_break_by_audio_hash(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    for h in ("hZ", "hA"):
        insert_file(conn, repo, f"t/{h.lower()}-1.mp3", size=100, audio_hash=h, hash_kind="audio")
        insert_file(conn, repo, f"t/{h.lower()}-2.mp3", size=200, audio_hash=h, hash_kind="audio")
    assert hashes(groups(conn, 0, 10)) == ["hA", "hZ"]


def test_art_never_enters_a_group(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    a1 = insert_file(conn, repo, "m/one.mp3", size=100, audio_hash="hM", hash_kind="audio")
    a2 = insert_file(conn, repo, "m/two.mp3", size=200, audio_hash="hM", hash_kind="audio")
    insert_file(
        conn,
        repo,
        "m/cover.jpg",
        kind="art",
        ext="jpg",
        size=777,
        audio_hash="hM",
        hash_kind="file",
    )
    page = groups(conn, 0, 10)
    assert len(page) == 1
    g = page[0]
    assert (g.copies, g.total_size) == (2, 300)
    assert sorted(m.file_id for m in g.members) == [a1, a2]


def test_members_ordered_by_path_key(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    zed = insert_file(conn, repo, "zed/last.mp3", size=300, audio_hash="hO", hash_kind="audio")
    amy = insert_file(conn, repo, "amy/first.mp3", size=100, audio_hash="hO", hash_kind="audio")
    mid = insert_file(conn, repo, "mid/middle.mp3", size=200, audio_hash="hO", hash_kind="audio")
    g = groups(conn, 0, 10)[0]
    assert [m.file_id for m in g.members] == [amy, mid, zed]


def test_members_are_file_rows(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    f = insert_file(conn, repo, "q/one.mp3", size=100, audio_hash="hQ", hash_kind="audio")
    g2 = insert_file(conn, repo, "q/two.mp3", size=200, audio_hash="hQ", hash_kind="audio")
    g = groups(conn, 0, 10)[0]
    assert all(isinstance(m, FileRow) for m in g.members)
    by_id = {m.file_id: m for m in g.members}
    assert by_id[f].path == "q/one.mp3"
    assert by_id[g2].size == 200
    assert by_id[f].audio_hash == "hQ"


def test_summary_counts_groups_extra_copies_reclaimable(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # hB: 2 copies, reclaimable 1000; hA: 3 copies, reclaimable 300; hU: singleton.
    insert_file(conn, repo, "b/one.mp3", size=1000, audio_hash="hB", hash_kind="audio")
    insert_file(conn, repo, "b/two.mp3", size=1500, audio_hash="hB", hash_kind="audio")
    insert_file(conn, repo, "a/one.mp3", size=100, audio_hash="hA", hash_kind="audio")
    insert_file(conn, repo, "a/two.mp3", size=200, audio_hash="hA", hash_kind="audio")
    insert_file(conn, repo, "a/three.mp3", size=300, audio_hash="hA", hash_kind="audio")
    insert_file(conn, repo, "u/unique.mp3", size=5000, audio_hash="hU", hash_kind="audio")
    assert summary(conn) == (2, 3, 1300)  # groups, extra copies, reclaimable bytes
    assert group_count(conn) == 2


def test_single_copy_and_unhashed_rows_excluded(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "s/one.mp3", size=100, audio_hash="hS", hash_kind="audio")
    insert_file(conn, repo, "s/unhashed.mp3")  # no audio_hash: invisible to the view
    assert groups(conn, 0, 10) == []
    assert group_count(conn) == 0
    assert summary(conn) == (0, 0, 0)


def test_limit_clamped_to_200(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    for i in range(250):
        h = f"h{i:03d}"
        insert_file(conn, repo, f"c{i:03d}/a.mp3", size=100 + i, audio_hash=h, hash_kind="audio")
        insert_file(conn, repo, f"c{i:03d}/b.mp3", size=1, audio_hash=h, hash_kind="audio")
    assert group_count(conn) == 250
    assert len(groups(conn, 0, 500)) == 200  # capped, not unlimited


def test_negative_offset_and_limit(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "n/one.mp3", size=100, audio_hash="hN", hash_kind="audio")
    insert_file(conn, repo, "n/two.mp3", size=200, audio_hash="hN", hash_kind="audio")
    assert groups(conn, -5, 10) == groups(conn, 0, 10)
    assert groups(conn, 0, -1) == []


def test_empty_library(tmp_path: Path):
    conn = migrated(tmp_path)
    assert groups(conn, 0, 10) == []
    assert group_count(conn) == 0
    assert summary(conn) == (0, 0, 0)


def test_dup_group_is_frozen():
    g = DupGroup(
        hash_kind="audio",
        audio_hash="h",
        copies=2,
        total_size=300,
        reclaimable=100,
        members=(),
    )
    with pytest.raises(FrozenInstanceError):
        g.reclaimable = 1  # type: ignore[misc]
