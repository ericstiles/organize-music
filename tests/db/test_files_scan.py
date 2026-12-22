"""Tests for applying reconciliation actions to the ``files`` table (PLAN §7).

``files_scan.apply`` turns one :class:`~organize_music.scan.reconcile.Action`
into the row mutation the scan job commits: it inserts a discovered row, sets
the status of changed/missing/returned rows, repaths a moved_externally row,
bumps ``row_version`` on every change, and writes one ``events`` row per action
except ``unchanged``. It commits nothing: the caller owns the transaction.
"""

import json
import sqlite3
from pathlib import Path

from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.files_scan import apply
from organize_music.models import FileRecord
from organize_music.paths import path_key
from organize_music.scan.reconcile import Action, DiskEntry

NOW = "2026-01-01T00:00:00Z"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> tuple[sqlite3.Connection, FilesRepo]:
    conn = open_conn(tmp_path / "library.db")
    migrate(conn, tmp_path / "library.db", tmp_path / "backups", NOW)
    return conn, FilesRepo(conn)


def seed(repo: FilesRepo, rel: str, size: int, mtime_ns: int, ext: str, kind: str) -> int:
    file_id = repo.insert_scanned(
        FileRecord(path=Path(rel), size=size, mtime_ns=mtime_ns, ext=ext), kind, NOW
    )
    repo.commit()
    return file_id


def get_row(conn: sqlite3.Connection, file_id: int):
    return FilesRepo(conn).get(file_id)


def events_for(conn: sqlite3.Connection, file_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events WHERE file_id = ? ORDER BY event_id", (file_id,)
    ).fetchall()


def test_discovered_inserts_row_and_event(tmp_path: Path) -> None:
    conn, repo = migrated(tmp_path)
    entry = DiskEntry(path="a/b.mp3", size=100, mtime_ns=5, kind="audio")
    file_id = apply(conn, Action("discovered", None, entry), None, NOW)

    assert file_id is not None
    row = get_row(conn, file_id)
    assert row.path == "a/b.mp3"
    assert row.kind == "audio"
    assert row.status == "present"
    assert row.size == 100
    assert row.mtime_ns == 5
    assert row.row_version == 1
    events = events_for(conn, file_id)
    assert len(events) == 1
    assert events[0]["kind"] == "discovered"


def test_changed_sets_status_and_bumps_version(tmp_path: Path) -> None:
    conn, repo = migrated(tmp_path)
    file_id = seed(repo, "a/b.mp3", 100, 5, "mp3", "audio")
    # Same path_key, different size and mtime -> the row is 'changed'.
    entry = DiskEntry(path="a/b.mp3", size=200, mtime_ns=6, kind="audio")
    apply(conn, Action("changed", file_id, entry), get_row(conn, file_id), NOW)

    row = get_row(conn, file_id)
    assert row.status == "changed"
    assert row.size == 200
    assert row.mtime_ns == 6
    assert row.row_version == 2
    assert [e["kind"] for e in events_for(conn, file_id)] == ["changed"]


def test_missing_sets_status_keeps_path_and_event(tmp_path: Path) -> None:
    conn, repo = migrated(tmp_path)
    file_id = seed(repo, "a/b.mp3", 100, 5, "mp3", "audio")
    apply(conn, Action("missing", file_id, None), get_row(conn, file_id), NOW)

    row = get_row(conn, file_id)
    assert row.status == "missing"
    assert row.path == "a/b.mp3"  # the last known path is kept
    assert row.row_version == 2
    assert [e["kind"] for e in events_for(conn, file_id)] == ["missing"]


def test_returned_sets_present_and_event(tmp_path: Path) -> None:
    conn, repo = migrated(tmp_path)
    file_id = seed(repo, "a/b.mp3", 100, 5, "mp3", "audio")
    conn.execute("UPDATE files SET status = 'missing' WHERE file_id = ?", (file_id,))
    repo.commit()
    entry = DiskEntry(path="a/b.mp3", size=100, mtime_ns=9, kind="audio")
    apply(conn, Action("returned", file_id, entry), get_row(conn, file_id), NOW)

    row = get_row(conn, file_id)
    assert row.status == "present"
    assert row.mtime_ns == 9
    assert row.row_version == 2
    assert [e["kind"] for e in events_for(conn, file_id)] == ["returned"]


def test_moved_externally_repaths_and_event(tmp_path: Path) -> None:
    conn, repo = migrated(tmp_path)
    file_id = seed(repo, "old/b.mp3", 100, 5, "mp3", "audio")
    entry = DiskEntry(path="new/b.mp3", size=100, mtime_ns=7, kind="audio")
    apply(conn, Action("moved_externally", file_id, entry), get_row(conn, file_id), NOW)

    row = get_row(conn, file_id)
    assert row.path == "new/b.mp3"
    assert row.path_key == path_key("new/b.mp3")
    assert row.last_path == "new/b.mp3"
    assert row.status == "present"
    assert row.row_version == 2
    events = events_for(conn, file_id)
    assert [e["kind"] for e in events] == ["moved_externally"]
    detail = json.loads(events[0]["detail_json"])
    assert detail["from"] == "old/b.mp3"
    assert detail["path"] == "new/b.mp3"


def test_unchanged_is_a_noop(tmp_path: Path) -> None:
    conn, repo = migrated(tmp_path)
    file_id = seed(repo, "a/b.mp3", 100, 5, "mp3", "audio")
    entry = DiskEntry(path="a/b.mp3", size=100, mtime_ns=5, kind="audio")
    result = apply(conn, Action("unchanged", file_id, entry), get_row(conn, file_id), NOW)

    assert result is None
    row = get_row(conn, file_id)
    assert row.status == "present"
    assert row.row_version == 1
    assert events_for(conn, file_id) == []
