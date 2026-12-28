"""Crash matrix for the batch runner (organize_music-dnl.10.3).

A crash in the middle of a batch must leave a state that recovery can repair:
a 3-unit batch is run against a :class:`~support.faulty_fs.FaultyFs` that cuts
power at every filesystem call (``before`` and ``after``), the surviving active
ops are driven to a terminal state by :func:`recover_all`, and
:func:`assert_consistent` confirms the library is consistent at rest (no content
lost, every present row matches disk, nothing left in flight).  The shapes
include a purged original (organize_music-71d): a unit whose destination
mirrors its source under the purge directory, whose crashed move recovery must
repair rather than leave for a human.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from pathlib import Path

import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls
from support.invariants import assert_consistent

from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.fsops.protocol import RealFs
from organize_music.jobs.worker import JobContext
from organize_music.ops.batch_runner import run_batch
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.ops.recover import recover_all
from organize_music.paths import path_key

NOW = "2026-03-01T00:00:00Z"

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

UnitSpec = tuple[str, str, str, str]  # (rel, kind, dst, dst_root)


def _open_migrated(db_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_dir / "library.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db_dir / "library.db", db_dir / "backups", NOW)
    return conn


def fid_for(conn: sqlite3.Connection, rel: str) -> int:
    return int(conn.execute("SELECT file_id FROM files WHERE path = ?", (rel,)).fetchone()[0])


class CrashEnv:
    """A library with one file per unit and a confirmed batch (one planned move
    op per unit, ``unit_seq`` 0..n-1) plus a queued ``batch`` job."""

    def __init__(self, base: Path, units: list[UnitSpec]) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        db_dir = self.work_dir / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        self.conn = _open_migrated(db_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.purge_dir.mkdir(parents=True, exist_ok=True)
        self.units = units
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
            self.fids.append(fid_for(self.conn, rel))
        oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        self.batch_id = oplog.create_batch("rename", "crash batch test", "{}")
        for i, (rel, _kind, dst, dst_root) in enumerate(units):
            row = self.conn.execute(
                "SELECT size, mtime_ns, row_version FROM files WHERE file_id = ?", (self.fids[i],)
            ).fetchone()
            params = plan_move_params(rel, dst, str(i))
            if dst_root and dst_root != "library":
                params = {**params, "dst_root": dst_root}
            oplog.add_op(
                self.batch_id,
                self.fids[i],
                unit_seq=i,
                step_seq=0,
                kind="move",
                expect=(rel, int(row["size"]), int(row["mtime_ns"]), int(row["row_version"])),
                params=params,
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

    def run(self, fs: RealFs) -> None:
        run_batch(self.batch_id, self.ctx(fs), self.job_ctx())


# The batch shapes the matrix sweeps: three audio units, two audio units plus
# a library-destination art unit (exercises the art rule at batch scale), and
# two audio units plus a purged original -- a unit whose destination mirrors
# its source under the purge directory (``src == dst`` with a ``'purge'``
# ``dst_root``, the shape ``plan_art`` persists).  ``assert_consistent``
# checks a present row against the library root or, when given, the purge
# folder (a completed purge move keeps its row present).
_BATCHES: list[list[UnitSpec]] = [
    [
        ("a/1.mp3", "audio", "b/1.mp3", "library"),
        ("a/2.mp3", "audio", "b/2.mp3", "library"),
        ("a/3.mp3", "audio", "b/3.mp3", "library"),
    ],
    [
        ("a/1.mp3", "audio", "b/1.mp3", "library"),
        ("a/2.mp3", "audio", "b/2.mp3", "library"),
        ("a/cover.jpg", "art", "b/cover.jpg", "library"),
    ],
    [
        ("a/1.mp3", "audio", "b/1.mp3", "library"),
        ("a/2.mp3", "audio", "a/2.mp3", "purge"),
        ("a/3.mp3", "audio", "b/3.mp3", "library"),
    ],
]


@pytest.mark.parametrize(
    "batch", _BATCHES, ids=["three-audio", "two-audio-one-purged-art", "one-purged-original"]
)
def test_crash_matrix_across_the_batch(tmp_path: Path, batch: list[UnitSpec]) -> None:
    # The starting content is known: every file we create holds ``content-<rel>``.
    original = Counter(
        {hashlib.sha256(f"content-{rel}".encode()).hexdigest(): 1 for rel, *_ in batch}
    )
    seed = CrashEnv(tmp_path / "seed", batch)
    n = count_calls(seed.run, RealFs())
    points = [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]
    assert points, "the batch must make at least one fs call"

    for crash_at, when in points:
        env = CrashEnv(tmp_path / f"crash-{crash_at}-{when}", batch)
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            env.run(fault)
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        # Recovery on a fresh engine against the real filesystem.
        report = recover_all(env.ctx(RealFs()))
        # An injected crash is a call-boundary cut, never a doubled entry, so
        # every unit must be repaired into a safe state, not left for a human.
        assert report.needs_attention == ()
        assert_consistent(
            env.root,
            env.conn,
            extra_dirs=(env.purge_dir, env.work_dir),
            original=original,
            purge_dir=env.purge_dir,
        )
        # A second recovery pass is a no-op: the library is already at rest, so
        # it is still consistent and still has nothing in flight.
        recover_all(env.ctx(RealFs()))
        assert_consistent(
            env.root,
            env.conn,
            extra_dirs=(env.purge_dir, env.work_dir),
            original=original,
            purge_dir=env.purge_dir,
        )
