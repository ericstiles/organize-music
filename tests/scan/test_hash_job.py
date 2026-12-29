"""Tests for the hash job handler (plan C3, issue organize_music-8su.7;
fingerprint step, issue organize_music-hpg.5).

``hash_handler`` is the ``hash`` job handler: it gates on the library mount
(LIBRARY_NOT_MOUNTED), selects the existing ``audio`` and ``art`` rows whose
hash is missing or whose validity stamp ``(hash_size, hash_mtime_ns)`` no
longer matches ``(size, mtime_ns)`` — and, for ``audio`` rows, whose
fingerprint stamp ``(fingerprint_size, fingerprint_mtime_ns)`` is missing or
stale — re-stats each file and skips it when the disk differs from the row
(the next scan catches it), hashes with
:func:`organize_music.audiohash.hasher.audio_hash` (audio payload for mp3/m4a,
whole file for art and unparseable audio), writes the four hash columns under
a compare-and-set on ``row_version`` (a ``rehashed`` event when the stored
hash changed), and, for audio rows, stores the Chromaprint fingerprint with
its stamp under the same compare-and-set (skipped, column left NULL, when
fpcalc is absent — the job never fails for that). It commits every 200 files,
reports progress, yields to a queued batch and honours a cancel request
(PLAN §6.4). The tests drive it through the single job worker (and, for the
pause case, a hand-built :class:`JobContext`), preceded by a scan where a row
must exist first. ``fpcalc`` is faked on ``PATH`` (or pointed at a
nonexistent binary) so the tests are independent of the host's install state.
"""

import json
import os
import sqlite3
from pathlib import Path

from organize_music.audiohash.hasher import audio_hash
from organize_music.config import Config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs import JobContext, JobWorker, utcnow
from organize_music.scan.hash_job import hash_handler
from organize_music.scan.scan_job import scan_handler

NOW = "2026-01-01T00:00:00Z"

# The fingerprint value the fake fpcalc prints (the same value the
# fingerprinter's own tests use).
FAKE_FINGERPRINT = "AAECAwQFBgcICQoL"

# A name that cannot exist on any host's PATH: passed as ``fpcalc_path`` when
# fpcalc must be deterministically absent (fingerprint() degrades to
# (None, None) via shutil.which finding nothing), regardless of what the host
# happens to have installed.
FPCALC_ABSENT = "organize-music-test-fpcalc-absent"


def _fake_fpcalc(bin_dir: Path, monkeypatch) -> None:
    """Put an executable fake ``fpcalc`` on PATH (a fixed fingerprint).

    ``bin_dir`` must be an executable location (the session-scoped
    ``exec_base`` fixture is noexec-tolerant). The fake ignores its
    arguments and prints a fixed real-shape ``--json`` payload.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"meta": {"file": {"name": "x", "length": 150.25}}, "fingerprint": FAKE_FINGERPRINT}
    )
    script = bin_dir / "fpcalc"
    script.write_text(f"#!/bin/sh\nprintf '%s' '{payload}'\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def setup_db(db_path: Path, tmp_path: Path) -> None:
    conn = open_conn(db_path)
    migrate(conn, db_path, tmp_path / "backups", NOW)
    conn.close()


def make_config(
    tmp_path: Path,
    library: Path,
    mount_is_point: bool = False,
    fpcalc_path: str = FPCALC_ABSENT,
) -> Config:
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
        fpcalc_path=fpcalc_path,
    )


def run_once(db_path: Path, kind: str, config: Config) -> int:
    """Enqueue a job of ``kind``, run the worker once, and return the job id."""
    conn = open_conn(db_path)
    repo = JobsRepo(conn, utcnow)
    job_id = repo.enqueue(kind)
    conn.close()
    handlers = {"scan": scan_handler, "hash": hash_handler}
    worker = JobWorker(
        db_path, handlers={kind: lambda ctx: handlers[kind](ctx, config)}, clock=utcnow
    )
    try:
        worker.run_once()
    finally:
        worker.stop()
    return job_id


def scan_once(db_path: Path, config: Config) -> int:
    return run_once(db_path, "scan", config)


def hash_once(db_path: Path, config: Config) -> int:
    return run_once(db_path, "hash", config)


def job_result(db_path: Path, job_id: int) -> tuple[str, dict[str, object]]:
    conn = open_conn(db_path)
    row = conn.execute("SELECT state, result_json FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    conn.close()
    return row["state"], json.loads(row["result_json"]) if row["result_json"] else {}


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


def test_hash_job_hashes_all_unhashed_rows(tmp_path: Path, library: Path) -> None:
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, library)
    scan_once(db_path, config)

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 5, "skipped": 0}
    rows = read_files(db_path)
    assert len(rows) == 5
    for row in rows:
        assert row["audio_hash"] is not None
        assert len(row["audio_hash"]) == 32  # 128-bit BLAKE2b
        assert row["hash_size"] == row["size"]
        assert row["hash_mtime_ns"] == row["mtime_ns"]
    learn = row_by_path(rows, "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3")
    assert learn["hash_kind"] == "audio"  # mp3 payload, tags skipped
    assert row_by_path(rows, "Jay-Z/The Blueprint/02 Takeover.m4a")["hash_kind"] == "audio"
    assert row_by_path(rows, "01 Billie Jean.MP3")["hash_kind"] == "audio"  # ext lowercased
    assert row_by_path(rows, "broken.mp3")["hash_kind"] == "file"  # 0-byte mp3: ambiguous
    # Art is whole-file hashed, with exactly the audio_hash of the whole bytes.
    cover = row_by_path(rows, "cover.jpg")
    assert cover["hash_kind"] == "file"
    assert cover["audio_hash"] == audio_hash(library / "cover.jpg", "jpg")[0]


def test_second_hash_run_hashes_nothing(
    tmp_path: Path, library: Path, exec_base: Path, monkeypatch
) -> None:
    """With fpcalc available, both stamps are current after run one: the second
    run selects nothing (art rows never carry a fingerprint and stay out of the
    staleness selection)."""
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    _fake_fpcalc(exec_base / "bin-fixedpoint", monkeypatch)
    config = make_config(tmp_path, library, fpcalc_path="fpcalc")
    scan_once(db_path, config)
    hash_once(db_path, config)
    before = read_files(db_path)
    # The audio rows are fingerprinted; the art row never is.
    cover = row_by_path(before, "cover.jpg")
    assert cover is not None and cover["fingerprint"] is None

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 0, "skipped": 0}
    after = read_files(db_path)
    assert len(before) == len(after)
    for a, b in zip(before, after, strict=True):
        assert a["audio_hash"] == b["audio_hash"]
        assert a["hash_kind"] == b["hash_kind"]
        assert a["hash_size"] == b["hash_size"]
        assert a["hash_mtime_ns"] == b["hash_mtime_ns"]
        assert a["fingerprint"] == b["fingerprint"]
        assert a["fingerprint_size"] == b["fingerprint_size"]
        assert a["fingerprint_mtime_ns"] == b["fingerprint_mtime_ns"]
        assert a["row_version"] == b["row_version"]  # the hash write bumps nothing


def test_touch_mtime_triggers_rehash(tmp_path: Path, library: Path) -> None:
    path = library / "Carbon Leaf" / "Echo Echo" / "01 Learn To Fly.mp3"
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, library)
    scan_once(db_path, config)
    hash_once(db_path, config)
    conn = open_conn(db_path)
    row0 = conn.execute(
        "SELECT * FROM files WHERE path = ?", (str(path.relative_to(library)),)
    ).fetchone()
    conn.close()
    old_mtime = row0["mtime_ns"]
    # A pure touch: same content, one second newer mtime.
    os.utime(path, ns=(old_mtime, old_mtime + 1_000_000_000))

    scan_once(db_path, config)  # records the new mtime: status 'changed'
    hash_id = hash_once(db_path, config)

    state, _ = job_result(db_path, hash_id)
    assert state == "succeeded"
    conn = open_conn(db_path)
    row = conn.execute(
        "SELECT * FROM files WHERE path = ?", (str(path.relative_to(library)),)
    ).fetchone()
    events = [
        e["kind"]
        for e in conn.execute("SELECT kind FROM events WHERE file_id = ?", (row["file_id"],))
    ]
    conn.close()
    assert row["audio_hash"] == row0["audio_hash"]  # same content: same digest
    assert row["hash_mtime_ns"] == old_mtime + 1_000_000_000  # the stamp advanced
    assert "rehashed" not in events  # the stored hash did not change


def test_content_change_emits_rehashed_event(tmp_path: Path, library: Path) -> None:
    rel = "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3"
    path = library / rel
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, library)
    scan_once(db_path, config)
    hash_once(db_path, config)
    conn = open_conn(db_path)
    row0 = conn.execute("SELECT * FROM files WHERE path = ?", (rel,)).fetchone()
    conn.close()
    path.write_bytes(b"X" * 400)  # different content, same name

    scan_once(db_path, config)
    hash_id = hash_once(db_path, config)

    state, _ = job_result(db_path, hash_id)
    assert state == "succeeded"
    conn = open_conn(db_path)
    row = conn.execute("SELECT * FROM files WHERE path = ?", (rel,)).fetchone()
    detail = conn.execute(
        "SELECT detail_json FROM events WHERE file_id = ? AND kind = 'rehashed'", (row["file_id"],)
    ).fetchone()
    conn.close()
    assert row["audio_hash"] != row0["audio_hash"]
    assert row["hash_size"] == 400
    assert detail is not None  # the stored hash changed: exactly one rehashed event
    data = json.loads(detail["detail_json"])
    assert data["from"] == row0["audio_hash"]
    assert data["to"] == row["audio_hash"]


def test_row_version_changed_mid_run_not_overwritten(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)
    scan_once(db_path, config)
    target = root / "a" / "one.mp3"

    def fake_audio_hash(path: Path, ext: str) -> tuple[str, str]:
        digest, kind = audio_hash(path, ext)
        if path == target:  # a concurrent writer bumps the version mid-run
            conn = open_conn(db_path)
            conn.execute("UPDATE files SET row_version = row_version + 1 WHERE path = 'a/one.mp3'")
            conn.commit()
            conn.close()
        return digest, kind

    monkeypatch.setattr("organize_music.scan.hash_job.audio_hash", fake_audio_hash)
    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 2, "skipped": 0}
    rows = read_files(db_path)
    assert row_by_path(rows, "a/one.mp3")["audio_hash"] is None  # compare-and-set failed
    assert row_by_path(rows, "a/two.mp3")["audio_hash"] is not None
    assert row_by_path(rows, "b.mp3")["audio_hash"] is not None
    conn = open_conn(db_path)
    file_id = conn.execute("SELECT file_id FROM files WHERE path = 'a/one.mp3'").fetchone()[0]
    events = [
        e["kind"] for e in conn.execute("SELECT kind FROM events WHERE file_id = ?", (file_id,))
    ]
    conn.close()
    assert "rehashed" not in events  # nothing was written: no rehashed event


def test_hash_yields_to_queued_batch_and_resumes(tmp_path: Path) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)
    scan_once(db_path, config)

    conn = open_conn(db_path)
    repo = JobsRepo(conn, utcnow)
    hash_id = repo.enqueue("hash")
    batch_id = repo.enqueue("batch")
    ctx = JobContext(repo.get(hash_id), conn, repo)
    first = hash_handler(ctx, config)
    assert first.state == "paused"
    repo.finish(batch_id, "succeeded")
    second = hash_handler(ctx, config)
    assert second.state == "succeeded"
    hashed = sum(
        1 for row in FilesRepo(conn).page(0, FilesRepo(conn).count()) if row.audio_hash is not None
    )
    conn.close()
    assert hashed == 3  # resumed without double-hashing


def test_vanished_file_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)
    scan_once(db_path, config)
    (root / "b.mp3").unlink()  # gone between the scan and the hash job

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 2, "skipped": 1}
    rows = read_files(db_path)
    assert row_by_path(rows, "b.mp3")["audio_hash"] is None
    assert row_by_path(rows, "a/one.mp3")["audio_hash"] is not None
    assert row_by_path(rows, "a/two.mp3")["audio_hash"] is not None


def test_unmounted_refuses_with_library_not_mounted(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root, mount_is_point=True)
    mounted = True
    monkeypatch.setattr("os.path.ismount", lambda path: mounted)
    scan_once(db_path, config)  # mounted: three present rows, unhashed
    mounted = False  # the drive is unplugged before the hash job

    hash_id = hash_once(db_path, config)

    conn = open_conn(db_path)
    job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (hash_id,)).fetchone()
    unhashed = conn.execute("SELECT COUNT(*) FROM files WHERE audio_hash IS NULL").fetchone()[0]
    conn.close()
    assert job["state"] == "failed"
    assert job["error_code"] == "LIBRARY_NOT_MOUNTED"
    assert unhashed == 3  # zero rows changed


def test_hash_job_stores_fingerprint_when_fpcalc_present(
    tmp_path: Path, exec_base: Path, monkeypatch
) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    _fake_fpcalc(exec_base / "bin-stores", monkeypatch)
    config = make_config(tmp_path, root, fpcalc_path="fpcalc")
    scan_once(db_path, config)

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 3, "skipped": 0}
    rows = read_files(db_path)
    assert len(rows) == 3
    for row in rows:
        assert row["audio_hash"] is not None  # the hash still happens
        assert row["fingerprint"] == FAKE_FINGERPRINT
        assert row["fingerprint_size"] == row["size"]  # the matching stamp
        assert row["fingerprint_mtime_ns"] == row["mtime_ns"]


def test_hash_job_still_hashes_when_fpcalc_absent(tmp_path: Path) -> None:
    root = tmp_path / "Music"
    build_lib(root)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, root)  # fpcalc_path: nonexistent binary
    scan_once(db_path, config)

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"  # absence is not a failure
    assert result == {"hashed": 3, "skipped": 0}
    for row in read_files(db_path):
        assert row["audio_hash"] is not None
        assert row["fingerprint"] is None  # skipped, left NULL
        assert row["fingerprint_size"] is None
        assert row["fingerprint_mtime_ns"] is None


def test_second_run_reprocesses_audio_rows_when_fpcalc_absent(
    tmp_path: Path, library: Path
) -> None:
    """Without fpcalc the fingerprint stamps stay NULL, so audio rows remain
    stale for the next run (the job retries them; idempotent writes).  Art
    rows carry no fingerprint and are never re-selected."""
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    config = make_config(tmp_path, library)  # fpcalc absent
    scan_once(db_path, config)
    hash_once(db_path, config)
    before = read_files(db_path)

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 4, "skipped": 0}  # the four audio rows, not the art row
    after = read_files(db_path)
    for a, b in zip(before, after, strict=True):
        assert a["audio_hash"] == b["audio_hash"]  # idempotent
        assert a["row_version"] == b["row_version"]
        if a["kind"] == "art":
            assert b["fingerprint"] is None


def test_stale_selection_includes_fingerprint_only_rows(
    tmp_path: Path, exec_base: Path, monkeypatch
) -> None:
    root = tmp_path / "Music"
    (root / "a").mkdir(parents=True)
    (root / "a" / "one.mp3").write_bytes(b"1" * 100)
    db_path = tmp_path / "library.db"
    setup_db(db_path, tmp_path)
    _fake_fpcalc(exec_base / "bin-fp-only", monkeypatch)
    config = make_config(tmp_path, root, fpcalc_path="fpcalc")
    scan_once(db_path, config)
    hash_once(db_path, config)  # both stamps now current

    # Make the fingerprint stamp stale while the hash stamp stays current.
    conn = open_conn(db_path)
    conn.execute("UPDATE files SET fingerprint_mtime_ns = fingerprint_mtime_ns - 1")
    conn.commit()
    conn.close()

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 1, "skipped": 0}  # selected despite the current hash
    conn = open_conn(db_path)
    row = conn.execute("SELECT * FROM files").fetchone()
    conn.close()
    assert row["fingerprint"] == FAKE_FINGERPRINT
    assert row["fingerprint_mtime_ns"] == row["mtime_ns"]  # the stamp was restored

    hash_id = hash_once(db_path, config)

    state, result = job_result(db_path, hash_id)
    assert state == "succeeded"
    assert result == {"hashed": 0, "skipped": 0}  # fixed point restored
