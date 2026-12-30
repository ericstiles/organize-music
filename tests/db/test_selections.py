"""Tests for selection snapshots (P4-3, organize_music-dnl.9, PLAN §9.5).

A selection is fixed at preview time: ``create`` stores the selected or
matching file_ids as a snapshot in the scratch database (opened by
:func:`~organize_music.db.drafts_db.open_drafts`), ``ids`` reads the frozen
list back in stored order, and ``prune`` drops old snapshots whole. Snapshots
live in ``state_dir/drafts.db`` and never in ``library.db`` (PLAN §6.4:
library.db keeps exactly one writer, the job worker).

``create`` takes the scratch connection; a :class:`FileQuery` is resolved
against the library through a separate ``library`` reader connection, because
the scratch database carries no ``files`` table.
"""

import re
import sqlite3
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.drafts_db import NAME, open_drafts
from organize_music.db.files_query import FileQuery, SortKey
from organize_music.db.files_repo import FilesRepo
from organize_music.db.selections import create, ids, prune
from organize_music.models import FileRecord

NOW = "2026-01-01T00:00:00Z"
LATER = "2026-01-02T00:00:00Z"


def open_lib(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> tuple[sqlite3.Connection, sqlite3.Connection]:
    """A migrated library.db (writer conn) and a fresh scratch drafts.db."""
    lib_path = tmp_path / "library.db"
    lib = open_lib(lib_path)
    migrate(lib, lib_path, tmp_path / "backups", NOW)
    dconn = open_drafts(tmp_path / "state" / NAME)
    return lib, dconn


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


# --- open_drafts -----------------------------------------------------------


def test_open_drafts_creates_the_scratch_database(tmp_path: Path):
    path = tmp_path / "state" / "nested" / NAME  # parent directories created
    dconn = open_drafts(path)
    assert path.is_file()
    tables = {
        row[0] for row in dconn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"selections", "drafts"} <= tables
    # The documented columns of each table.
    sel_cols = [row[1] for row in dconn.execute("PRAGMA table_info(selections)")]
    assert sel_cols == ["snapshot_id", "file_id", "created_at"]
    drafts_cols = [row[1] for row in dconn.execute("PRAGMA table_info(drafts)")]
    assert drafts_cols == ["draft_id", "kind", "request_json", "units_json", "created_at"]
    # Reopening is idempotent (CREATE TABLE IF NOT EXISTS).
    again = open_drafts(path)
    tables = {
        row[0] for row in again.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"selections", "drafts"} <= tables


def test_open_drafts_coexists_with_the_mirror_tables(tmp_path: Path):
    """The mirror tables (web/drafts.py) and the new ones share the file."""
    from organize_music.web import drafts as web_drafts

    state = tmp_path / "state"
    web_drafts.open_drafts(state)
    dconn = open_drafts(state / NAME)
    tables = {
        row[0] for row in dconn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"batches", "operations", "selections", "drafts"} <= tables
    # And the reverse order (the mirror tables opened second) works the same way.
    state2 = tmp_path / "state2"
    open_drafts(state2 / NAME)
    web_drafts.open_drafts(state2)
    tables = {
        row[0]
        for row in web_drafts.open_drafts(state2).execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert {"batches", "operations", "selections", "drafts"} <= tables


# --- create ----------------------------------------------------------------


def test_create_from_ids_returns_a_uuid4_hex_id(tmp_path: Path):
    lib, dconn = migrated(tmp_path)
    snapshot = create(dconn, NOW, ids=[3, 1, 2])
    assert re.fullmatch(r"[0-9a-f]{32}", snapshot)
    assert ids(dconn, snapshot) == [3, 1, 2]  # stored in the given order
    rows = dconn.execute(
        "SELECT created_at FROM selections WHERE snapshot_id = ?", (snapshot,)
    ).fetchall()
    assert len(rows) == 3
    assert all(r[0] == NOW for r in rows)
    # library.db holds no scratch data of its own.
    assert lib.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0


def test_create_from_a_file_query(tmp_path: Path):
    lib, dconn = migrated(tmp_path)
    repo = FilesRepo(lib)
    mp3s = [
        insert_file(lib, repo, "x/ten.mp3"),
        insert_file(lib, repo, "x/01.mp3"),
        insert_file(lib, repo, "x/02.mp3"),
    ]
    insert_file(lib, repo, "y/04.flac", ext="flac")
    insert_file(lib, repo, "cover.jpg", kind="art", ext="jpg")
    snapshot = create(dconn, NOW, fq=FileQuery(ext="mp3"), library=lib)
    assert set(ids(dconn, snapshot)) == set(mp3s)
    assert len(ids(dconn, snapshot)) == 3


def test_create_from_a_file_query_applies_all_filter_clauses(tmp_path: Path):
    lib, dconn = migrated(tmp_path)
    repo = FilesRepo(lib)
    a = insert_file(lib, repo, "x/one.mp3", title="One", title_src="tag")
    b = insert_file(lib, repo, "x/two.mp3", title="Two", title_src="tag", status="missing")
    insert_file(lib, repo, "y/three.mp3", title="Three", title_src="tag")
    snapshot = create(
        dconn, NOW, fq=FileQuery(status="present", ext="mp3", folder="x"), library=lib
    )
    assert ids(dconn, snapshot) == [a]
    assert b not in ids(dconn, snapshot)


def test_create_with_neither_argument_raises(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    with pytest.raises(ValueError):
        create(dconn, NOW)


def test_create_with_both_arguments_raises(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    with pytest.raises(ValueError):
        create(dconn, NOW, ids=[1], fq=FileQuery())


def test_create_from_a_file_query_requires_the_library_connection(tmp_path: Path):
    lib, dconn = migrated(tmp_path)
    FilesRepo(lib).insert_scanned(record("x/one.mp3"), "audio", NOW)
    with pytest.raises(ValueError):
        create(dconn, NOW, fq=FileQuery())  # no library= given


def test_create_cap_exceeded_raises(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    with pytest.raises(ValueError):
        create(dconn, NOW, ids=[1, 2, 3], cap=2)
    # The cap itself is allowed ("> cap" raises, "== cap" does not).
    snapshot = create(dconn, NOW, ids=[1, 2, 3], cap=3)
    assert len(ids(dconn, snapshot)) == 3


def test_create_cap_exceeded_by_a_query(tmp_path: Path):
    lib, dconn = migrated(tmp_path)
    repo = FilesRepo(lib)
    for i in range(4):
        insert_file(lib, repo, f"x/0{i}.mp3")
    with pytest.raises(ValueError):
        create(dconn, NOW, fq=FileQuery(), library=lib, cap=3)


def test_create_duplicate_ids_raises(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    with pytest.raises(ValueError):
        create(dconn, NOW, ids=[1, 1])


def test_create_never_writes_the_library(tmp_path: Path):
    """The snapshot rows land in the scratch database, never in library.db."""
    lib, dconn = migrated(tmp_path)
    lib_path = Path(lib.execute("PRAGMA database_list").fetchone()[2])
    repo = FilesRepo(lib)
    insert_file(lib, repo, "x/one.mp3")
    insert_file(lib, repo, "x/two.mp3")
    lib.commit()  # visible to the fresh connection below
    snapshot = create(dconn, NOW, ids=[1, 2])
    create(dconn, NOW, fq=FileQuery(), library=lib)
    # A fresh connection to library.db: no scratch table, rows untouched.
    fresh = open_lib(lib_path)
    tables = {row[0] for row in fresh.execute("SELECT name FROM sqlite_master")}
    assert "selections" not in tables and "drafts" not in tables
    assert fresh.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2
    fresh.close()
    # The rows are in the scratch database instead.
    assert len(ids(dconn, snapshot)) == 2


def test_failed_insert_rolls_back_the_snapshot(tmp_path: Path):
    """A failing insert leaves no partial snapshot (rollback, then raise)."""
    _, dconn = migrated(tmp_path)
    dconn.execute("PRAGMA query_only=ON")  # every write now fails
    with pytest.raises(sqlite3.OperationalError):
        create(dconn, NOW, ids=[1, 2, 3])
    assert dconn.execute("SELECT COUNT(*) FROM selections").fetchone()[0] == 0


# --- ids -------------------------------------------------------------------


def test_ids_preserves_the_given_order(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    snapshot = create(dconn, NOW, ids=[5, 1, 9, 3, 7])
    assert ids(dconn, snapshot) == [5, 1, 9, 3, 7]  # stored order, not sorted


def test_ids_of_an_unknown_snapshot_is_empty(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    assert ids(dconn, "not-a-snapshot") == []


def test_ids_from_a_query_snapshot_follow_the_query_order(tmp_path: Path):
    lib, dconn = migrated(tmp_path)
    repo = FilesRepo(lib)
    f1 = insert_file(lib, repo, "a/one.mp3", size=100)
    f2 = insert_file(lib, repo, "b/two.mp3", size=200)
    f3 = insert_file(lib, repo, "c/three.mp3", size=300)
    snapshot = create(dconn, NOW, fq=FileQuery(sort=SortKey.SIZE, descending=True), library=lib)
    assert ids(dconn, snapshot) == [f3, f2, f1]


# --- prune -----------------------------------------------------------------


def test_prune_removes_old_snapshots_only(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    old = create(dconn, NOW, ids=[1, 2])
    new = create(dconn, LATER, ids=[3, 4])
    # Strictly before LATER: the old snapshot's rows go, the new one stays.
    deleted = prune(dconn, LATER)
    assert deleted == 2
    assert ids(dconn, old) == []
    assert ids(dconn, new) == [3, 4]


def test_prune_is_a_noop_when_nothing_is_old(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    create(dconn, LATER, ids=[3, 4])
    assert prune(dconn, NOW) == 0  # nothing created strictly before NOW
    # And a boundary at or after every row drops everything.
    assert prune(dconn, "2026-01-03T00:00:00Z") == 2


def test_prune_drops_a_snapshot_whole(tmp_path: Path):
    _, dconn = migrated(tmp_path)
    a = create(dconn, NOW, ids=[1, 2, 3])
    create(dconn, LATER, ids=[4])
    prune(dconn, LATER)
    rows = dconn.execute("SELECT COUNT(*) FROM selections WHERE snapshot_id = ?", (a,)).fetchone()
    assert rows[0] == 0  # no partial snapshot survives
