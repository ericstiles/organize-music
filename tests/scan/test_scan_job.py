"""Tests for the scan job handler (PLAN §7, §6.5, issue organize_music-6tj.8).

``scan_handler`` is the ``scan`` job handler: it gates on the library mount
(LIBRARY_NOT_MOUNTED), walks the library stat-only, reconciles against the
``files`` rows, applies the actions, re-reads tags for discovered/changed
audio, commits every 200 files, reports progress, and yields to a queued batch
or honours a cancel request. The tests drive it through the single job worker
(and, for the pause case, a hand-built :class:`JobContext`).
"""

import json
import sqlite3
from pathlib import Path

import pytest

from organize_music.config import Config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import JobContext, JobWorker, utcnow
from organize_music.scan.scan_job import scan_handler

NOW = "2026-01-01T00:00:00Z"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def setup_db(db_path: Path, tmp_path: Path) -> None:
    conn = open_conn(db_path)
    migrate(conn, db_path, tmp_path / "backups", NOW)
    conn.close()


def make_config(tmp_path: Path, library: Path, mount_is_point: bool = False) -> Config:
    return Config(
        library=library,
        index=tmp_path / "index.db",
        reports=tmp_path / "reports",
        quarantine=tmp_path / "quarantine",
        folder_format="${artist}/${album}/${track}-${title}.${ext}",
        skip_folders=(),
        library_mount=library,
        library_mount_is_mount_point=mount_is_point,
        work_dir=tmp_path / "work",
        purge_dir=tmp_path / "purge",
        state_dir=tmp_path,
        bind_host="127.0.0.1",
        bind_port=8765,
        mutations_enabled=True,
    )


def scan_once(db_path: Path, config: Config) -> int:
    """Enqueue a ``scan`` job, run the worker once, and return the job id."""
    conn = open_conn(db_path)
    repo = JobsRepo(conn, utcnow)
    scan_id = repo.enqueue("scan")
    conn.close()
    worker = JobWorker(
        db_path, handlers={"scan": lambda ctx: scan_handler(ctx, config)}, clock=utcnow
    )
    try:
        worker.run_once()
    finally:
        worker.stop()
    return scan_id


def read_files(db_path: Path) -> list[sqlite3.Row]:
    conn = open_conn(db_path)
    rows = conn.execute("SELECT * FROM files ORDER BY path_key, file_id").fetchall()
    conn.close()
    return rows


def row_by_path(rows: list[sqlite3.Row], path: str) -> sqlite3.Row | None:
    for row in rows:
        if row["path"] == path:
            return row
    return None


def build_lib(root: Path) -> None:
    """A temp library with three audio files of distinct sizes."""
    (root / "a").mkdir(parents=True, exist_ok=True)
    (root / "a" / "one.mp3").write_bytes(b"1" * 100)
    (root / "a" / "two.mp3").write_bytes(b"2" * 200)
    (root / "b.mp3").write_bytes(b"3" * 300)


def test_scan_populates_audio_and_art_rows_with_tags(tmp_path: Path, library: Path) -> None:
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, library)
    scan_once(db_path, config)

    rows = read_files(db_path)
    # Four audio files plus the cover image.
    assert len(rows) == 5
    assert {r["path"] for r in rows} == {
        "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3",
        "Jay-Z/The Blueprint/02 Takeover.m4a",
        "01 Billie Jean.MP3",
        "cover.jpg",
        "broken.mp3",
    }
    learn = row_by_path(rows, "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3")
    assert learn["kind"] == "audio"
    assert learn["status"] == "present"
    assert learn["artist"] == "Carbon Leaf"
    assert learn["artist_src"] == "tag"
    assert learn["title"] == "Learn To Fly"
    assert learn["album"] == "Echo Echo"
    assert learn["raw_tags"] is not None
    cover = row_by_path(rows, "cover.jpg")
    assert cover["kind"] == "art"
    assert cover["status"] == "present"
    assert cover["artist"] is None
    assert cover["artist_src"] == "missing"
    assert cover["raw_tags"] is None
    broken = row_by_path(rows, "broken.mp3")
    assert broken["kind"] == "audio"
    assert broken["read_error"] is not None


def test_scan_rename_yields_moved_externally(tmp_path: Path) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)

    scan_once(db_path, config)
    conn = open_conn(db_path)
    file_id = conn.execute("SELECT file_id FROM files WHERE path = 'a/one.mp3'").fetchone()[0]
    conn.close()
    (root / "a" / "one.mp3").rename(root / "moved.mp3")
    scan_once(db_path, config)

    rows = read_files(db_path)
    moved = row_by_path(rows, "moved.mp3")
    assert moved is not None
    assert row_by_path(rows, "a/one.mp3") is None
    assert moved["file_id"] == file_id
    assert moved["status"] == "present"
    conn = open_conn(db_path)
    events = conn.execute("SELECT kind FROM events WHERE file_id = ?", (file_id,)).fetchall()
    conn.close()
    assert "moved_externally" in [e["kind"] for e in events]


def test_scan_delete_yields_missing(tmp_path: Path) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)

    scan_once(db_path, config)
    conn = open_conn(db_path)
    file_id = conn.execute("SELECT file_id FROM files WHERE path = 'b.mp3'").fetchone()[0]
    conn.close()
    (root / "b.mp3").unlink()
    scan_once(db_path, config)

    rows = read_files(db_path)
    gone = row_by_path(rows, "b.mp3")
    assert gone is not None
    assert gone["status"] == "missing"
    conn = open_conn(db_path)
    events = conn.execute("SELECT kind FROM events WHERE file_id = ?", (file_id,)).fetchall()
    conn.close()
    assert "missing" in [e["kind"] for e in events]


def test_unmounted_refuses_with_library_not_mounted(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root, mount_is_point=True)
    monkeypatch.setattr("os.path.ismount", lambda path: False)

    scan_id = scan_once(db_path, config)

    conn = open_conn(db_path)
    job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (scan_id,)).fetchone()
    count = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    conn.close()
    assert job["state"] == "failed"
    assert job["error_code"] == "LIBRARY_NOT_MOUNTED"
    assert count == 0  # zero rows changed


def test_scan_yields_to_queued_batch_and_resumes(tmp_path: Path) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)

    conn = open_conn(db_path)
    repo = JobsRepo(conn, utcnow)
    scan_id = repo.enqueue("scan")
    batch_id = repo.enqueue("batch")
    conn.close()

    conn = open_conn(db_path)
    repo = JobsRepo(conn, utcnow)
    ctx = JobContext(repo.get(scan_id), conn, repo)
    first = scan_handler(ctx, config)
    assert first.state == "paused"
    repo.finish(batch_id, "succeeded")
    second = scan_handler(ctx, config)
    assert second.state == "succeeded"
    assert FilesRepo(conn).count() == 3  # resumed without duplicate rows
    conn.close()


def _is_case_insensitive(base: Path) -> bool:
    """Detect a case-insensitive filesystem using a probe in a scratch subdir.

    Same probe as ``tests/fsops/test_primitives.py``: a case-insensitive
    filesystem (e.g. the default APFS on macOS) cannot hold ``a.mp3`` and
    ``A.mp3`` side by side (writing one clobbers the other), so the
    case-variant scan test below cannot run there; a case-sensitive one
    (Linux ext4/tmpfs) keeps both. Detected at run time by a write +
    existence probe, never by platform name.
    """
    probe_dir = base / "_cs_probe"
    probe_dir.mkdir(exist_ok=True)
    (probe_dir / "caseprobe.txt").write_text("x")
    # os.path.exists honours case-insensitivity; os.listdir does not.
    return (probe_dir / "CaseProbe.TXT").exists()


def test_scan_case_variants_stable_and_surfaced(tmp_path: Path) -> None:
    # Skipped where the tmp filesystem folds case (e.g. macOS default APFS):
    # ``A.mp3`` and ``a.mp3`` cannot coexist there, so the collision this test
    # exercises is impossible. The pure reconcile.diff/dedupe unit tests
    # still cover the collapse logic without a disk. The skip must come
    # before the ``unindexed`` assert: with nothing dropped that key is absent.
    if _is_case_insensitive(tmp_path):
        pytest.skip("case-insensitive tmp fs: case-variant names cannot coexist")
    # Two files that casefold to one path_key: exactly one row with stable
    # data (status present) across two scans, and the unindexable twin
    # surfaced in each job result instead of corrupting the row.
    root = tmp_path / "Music"
    z = root / "z_dup"
    z.mkdir(parents=True)
    (z / "A.mp3").write_bytes(b"A" * 100)
    (z / "a.mp3").write_bytes(b"B" * 250)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)

    scan_id = scan_once(db_path, config)
    conn = open_conn(db_path)
    job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (scan_id,)).fetchone()
    conn.close()
    assert job["state"] == "succeeded"
    rows = read_files(db_path)
    assert len(rows) == 1
    assert rows[0]["path"] == "z_dup/A.mp3"
    assert rows[0]["size"] == 100
    assert rows[0]["status"] == "present"
    assert json.loads(job["result_json"])["unindexed"] == [
        {"path": "z_dup/a.mp3", "reason": "path_key taken"}
    ]

    # Second scan: the row keeps its own file's data (no flip-flop), its
    # version is untouched (unchanged), and the twin is still surfaced.
    scan_once(db_path, config)
    rows = read_files(db_path)
    assert len(rows) == 1
    assert rows[0]["path"] == "z_dup/A.mp3"
    assert rows[0]["size"] == 100
    assert rows[0]["status"] == "present"
    assert rows[0]["row_version"] == 1
