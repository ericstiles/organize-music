"""Tests for the batch runner art-unit rule (organize_music-dnl.10.3).

An art unit must only run when the audio it belongs to was moved: in
``run_batch`` an art unit runs only if every audio unit from its source
folder committed; otherwise it is skipped and counted in ``skipped``. Art
units whose destination is ``purge`` use the purge destination root
(organize_music-dnl.10.1). The planner appends art units after the audio
units (PLAN §6.8), so by the time a unit is an art unit the batch's audio
has already run.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.fsops.protocol import RealFs
from organize_music.jobs.worker import JobContext
from organize_music.ops.batch_runner import BatchResult, run_batch
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.paths import path_key

NOW = "2026-03-01T00:00:00Z"

# Every column the 0001 schema requires for a present row (audio or art).
_INSERT = (
    "INSERT INTO files "
    "(path, path_key, last_path, status, kind, size, mtime_ns, ext, "
    "artist, artist_src, album_artist, album_artist_src, album, album_src, "
    "title, title_src, track_number, track_number_src, disc_number, "
    "disc_number_src, year, year_src, genre, genre_src, row_version, "
    "first_seen_at, updated_at) "
    "VALUES (?, ?, ?, 'present', ?, ?, ?, ?, "
    "'a', 'tag', 'a', 'tag', 'a', 'tag', 't', 'tag', '1', 'tag', '1', 'tag', "
    "'2001', 'tag', 'Rock', 'tag', 1, ?, ?)"
)

# A unit spec: (source rel path, file kind, destination rel path, dst_root).
UnitSpec = tuple[str, str, str, str]


def _open_migrated(db_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_dir / "library.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db_dir / "library.db", db_dir / "backups", NOW)
    return conn


def fid_for(conn: sqlite3.Connection, rel: str) -> int:
    return int(conn.execute("SELECT file_id FROM files WHERE path = ?", (rel,)).fetchone()[0])


class ArtEnv:
    """A library with one file per unit and a confirmed batch with one planned
    move op per unit (``unit_seq`` 0..n-1), plus a queued ``batch`` job.

    ``units`` is a list of ``(rel, kind, dst, dst_root)``; ``kind`` is
    ``'audio'`` or ``'art'`` and ``dst_root`` is ``'library'`` or ``'purge'``.
    """

    def __init__(self, base: Path, units: list[UnitSpec]) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        db_dir = self.work_dir / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        self.conn = _open_migrated(db_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.purge_dir.mkdir(parents=True, exist_ok=True)  # the purge base pre-exists
        self.units = units
        self.srcs: list[str] = []
        self.fids: list[int] = []
        for rel, kind, _dst, _dst_root in units:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"content-{rel}".encode())
            st = path.stat()
            ext = rel.rpartition(".")[2] or "bin"
            self.conn.execute(
                _INSERT,
                (rel, path_key(rel), rel, kind, st.st_size, st.st_mtime_ns, ext, NOW, NOW),
            )
            self.conn.commit()
            self.srcs.append(rel)
            self.fids.append(fid_for(self.conn, rel))
        oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        self.batch_id = oplog.create_batch("rename", "art batch test", "{}")
        self.op_ids: list[int] = []
        for i, (rel, _kind, dst, dst_root) in enumerate(units):
            row = self.conn.execute(
                "SELECT size, mtime_ns, row_version FROM files WHERE file_id = ?", (self.fids[i],)
            ).fetchone()
            params = plan_move_params(rel, dst, str(i))
            if dst_root and dst_root != "library":
                params = {**params, "dst_root": dst_root}
            self.op_ids.append(
                oplog.add_op(
                    self.batch_id,
                    self.fids[i],
                    unit_seq=i,
                    step_seq=0,
                    kind="move",
                    expect=(rel, int(row["size"]), int(row["mtime_ns"]), int(row["row_version"])),
                    params=params,
                )
            )
        self.repo = JobsRepo(self.conn, lambda: NOW)
        self.job_id = self.repo.enqueue("batch", self.batch_id)
        self.job = self.repo.get(self.job_id)

    def ctx(self, fs: RealFs) -> OpContext:
        oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        return OpContext(
            root=self.root,
            work_dir=self.work_dir,
            purge_dir=self.purge_dir,
            fs=fs,
            oplog=oplog,
            conn=self.conn,
            clock=lambda: NOW,
        )

    def job_ctx(self) -> JobContext:
        return JobContext(self.job, self.conn, self.repo)

    def batch(self) -> sqlite3.Row:
        return self.conn.execute(
            "SELECT * FROM batches WHERE batch_id = ?", (self.batch_id,)
        ).fetchone()

    def ops(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT unit_seq, state, error_code FROM operations "
            "WHERE batch_id = ? ORDER BY unit_seq, step_seq",
            (self.batch_id,),
        ).fetchall()

    def holds(self, rel: str, content: bytes) -> bool:
        path = self.root / rel
        return path.is_file() and path.read_bytes() == content

    def in_purge(self, rel: str, content: bytes) -> bool:
        path = self.purge_dir / rel
        return path.is_file() and path.read_bytes() == content

    def take(self, rel: str, content: bytes = b"someone-elses-bytes") -> None:
        """Pre-create a destination so a move into it hits a COLLISION."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


# --------------------------------------------------------------------------- #
# art follows audio: run only when the folder's audio committed
# --------------------------------------------------------------------------- #


def test_art_unit_runs_when_its_folder_audio_all_committed(tmp_path: Path) -> None:
    env = ArtEnv(
        tmp_path,
        [
            ("a/1.mp3", "audio", "b/1.mp3", "library"),
            ("a/cover.jpg", "art", "b/cover.jpg", "library"),
        ],
    )
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=2, failed=0, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        2,
        2,
        0,
        0,
    )
    ops = env.ops()
    assert [op["state"] for op in ops] == ["committed", "committed"]
    assert env.holds("b/1.mp3", b"content-a/1.mp3")
    assert env.holds("b/cover.jpg", b"content-a/cover.jpg")


def test_art_unit_skipped_when_its_folder_audio_failed(tmp_path: Path) -> None:
    env = ArtEnv(
        tmp_path,
        [
            ("a/1.mp3", "audio", "b/1.mp3", "library"),
            ("a/cover.jpg", "art", "b/cover.jpg", "library"),
        ],
    )
    env.take("b/1.mp3")  # the audio move collides and fails
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=0, failed=1, skipped=1, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        2,
        0,
        1,
        1,
    )
    ops = env.ops()
    assert ops[0]["state"] == "failed"
    assert ops[0]["error_code"] == "COLLISION"
    assert ops[1]["state"] == "skipped"  # the art was not run
    # The art file stayed exactly where it was; nothing was moved for it.
    assert env.holds("a/cover.jpg", b"content-a/cover.jpg")
    assert not (env.root / "b/cover.jpg").exists()


def test_art_unit_skipped_when_any_of_its_folder_audio_failed(tmp_path: Path) -> None:
    env = ArtEnv(
        tmp_path,
        [
            ("a/1.mp3", "audio", "b/1.mp3", "library"),
            ("a/2.mp3", "audio", "b/2.mp3", "library"),
            ("a/cover.jpg", "art", "b/cover.jpg", "library"),
        ],
    )
    env.take("b/2.mp3")  # only the second audio fails
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=1, failed=1, skipped=1, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        3,
        1,
        1,
        1,
    )
    ops = env.ops()
    assert ops[0]["state"] == "committed"
    assert ops[1]["state"] == "failed"
    assert ops[2]["state"] == "skipped"
    assert env.holds("a/cover.jpg", b"content-a/cover.jpg")


def test_art_unit_runs_when_only_other_folder_audio_failed(tmp_path: Path) -> None:
    env = ArtEnv(
        tmp_path,
        [
            ("a/1.mp3", "audio", "b/1.mp3", "library"),
            ("c/cover.jpg", "art", "d/cover.jpg", "library"),
        ],
    )
    env.take("b/1.mp3")  # the audio in folder 'a' fails
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=1, failed=1, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        2,
        1,
        1,
        0,
    )
    ops = env.ops()
    assert ops[0]["state"] == "failed"
    assert ops[1]["state"] == "committed"  # art in 'c' still follows
    assert env.holds("d/cover.jpg", b"content-c/cover.jpg")


def test_art_unit_at_library_root_runs_on_its_own(tmp_path: Path) -> None:
    # Art with no audio in its folder (the root) runs: every (zero) audio unit
    # committed vacuously, so it is not gated.
    env = ArtEnv(
        tmp_path,
        [
            ("cover.jpg", "art", "albums/cover.jpg", "library"),
        ],
    )
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=1, failed=0, skipped=0, partial=(), stopped_by=None)
    ops = env.ops()
    assert ops[0]["state"] == "committed"
    assert env.holds("albums/cover.jpg", b"content-cover.jpg")


# --------------------------------------------------------------------------- #
# art units whose destination is purge (organize_music-dnl.10.1)
# --------------------------------------------------------------------------- #


def test_purged_art_runs_when_its_folder_audio_committed(tmp_path: Path) -> None:
    env = ArtEnv(
        tmp_path,
        [
            ("a/1.mp3", "audio", "b/1.mp3", "library"),
            ("a/cover.jpg", "art", "a/cover.jpg", "purge"),
        ],
    )
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=2, failed=0, skipped=0, partial=(), stopped_by=None)
    ops = env.ops()
    assert [op["state"] for op in ops] == ["committed", "committed"]
    # The purged original lands in the purge folder at its original path.
    assert env.in_purge("a/cover.jpg", b"content-a/cover.jpg")
    assert not (env.root / "a/cover.jpg").exists()


def test_purged_art_skipped_when_its_folder_audio_failed(tmp_path: Path) -> None:
    env = ArtEnv(
        tmp_path,
        [
            ("a/1.mp3", "audio", "b/1.mp3", "library"),
            ("a/cover.jpg", "art", "a/cover.jpg", "purge"),
        ],
    )
    env.take("b/1.mp3")  # the audio fails
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=0, failed=1, skipped=1, partial=(), stopped_by=None)
    ops = env.ops()
    assert ops[0]["state"] == "failed"
    assert ops[1]["state"] == "skipped"
    # The art stayed put: it was not purged.
    assert env.holds("a/cover.jpg", b"content-a/cover.jpg")
    assert not env.in_purge("a/cover.jpg", b"content-a/cover.jpg")
