"""Crash matrix over a 2-unit edit batch (organize_music-mau.17).

A crash in the middle of a retag-then-move batch must leave a state that
recovery can repair: the batch is run against a
:class:`~support.faulty_fs.FaultyFs` that cuts power at every filesystem
call (``before`` and ``after``), the surviving active ops are driven to a
terminal state by :func:`recover_all`, and the batch is re-run (the restart)
so the units the crash left untouched finish.  Afterwards the library is
consistent at rest: every file has either both changes (the retag and the
move committed, the row at the new path), or only the retag (the move did
not commit; the row keeps the original path with the new tag), or neither
(nothing committed; the row and the file are as found) -- and no op is left
non-terminal.  Follows the existing matrix in
``tests/ops/test_batch_runner_crash.py`` (same helpers, same
``recover_all`` and consistency assertion).

The retag swaps a re-tagged copy in at the library path, so the move step's
precondition is the POST-retag state: the tagged size and mtime and the row
version bumped by the retag's commit.  The mtime is not predictable (the tag
write re-saves the copy), so this test pins it (as
``tests/ops/test_batch_runner_edit.py`` does): a patched ``write_fields``
applies the real tag write and then ``utime``s the copy to ``PIN_NS``, and
the tagged bytes and size are precomputed the same way (a mediafile save is
deterministic for identical input bytes).  The free-space precondition is
stubbed as in ``tests/ops/test_retag.py``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from collections import Counter
from pathlib import Path

import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls
from support.invariants import assert_consistent

import organize_music.ops.retag as retag_mod
import organize_music.ops.unit_precheck as unit_precheck_mod
from organize_music.audiohash import audio_hash
from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.fsops.protocol import RealFs
from organize_music.jobs.worker import JobContext
from organize_music.ops.batch_runner import run_batch
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.ops.recover import recover_all
from organize_music.ops.retag import plan_retag_params
from organize_music.ops.states import TERMINAL
from organize_music.paths import path_key
from organize_music.tags.writer import write_fields

NOW = "2026-03-01T00:00:00Z"
# The mtime (ns) the pinned tag write sets on the re-tagged copy.
PIN_NS = 1_700_000_000_000_000_000
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

# Every column the 0001 schema requires for a present audio row.
_INSERT = (
    "INSERT INTO files "
    "(path, path_key, last_path, status, kind, size, mtime_ns, ext, "
    "artist, artist_src, album_artist, album_artist_src, album, album_src, "
    "title, title_src, track_number, track_number_src, disc_number, "
    "disc_number_src, year, year_src, genre, genre_src, row_version, "
    "first_seen_at, updated_at) "
    "VALUES (?, ?, ?, 'present', 'audio', ?, ?, ?, "
    "'a', 'tag', 'a', 'tag', 'a', 'tag', 't', 'tag', '1', 'tag', '1', 'tag', "
    "'2001', 'tag', 'Rock', 'tag', 1, ?, ?)"
)


def _pinning_write_fields(path: Path, ext: str, changes: object) -> None:
    """The real tag write, with the result's mtime pinned to ``PIN_NS``."""
    write_fields(path, ext, changes)  # type: ignore[arg-type]
    os.utime(path, ns=(PIN_NS, PIN_NS))


def _tagged_probe(src: Path, ext: str, after: dict[str, object]) -> tuple[bytes, int]:
    """The exact bytes and size a copy of ``src`` gets from the same tag
    write (a mediafile save is deterministic for identical input bytes)."""
    scratch = src.with_name(f"tagged-probe-{src.name}")
    shutil.copyfile(src, scratch)
    write_fields(scratch, ext, after)
    data = scratch.read_bytes()
    size = scratch.stat().st_size
    scratch.unlink()
    return data, size


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the tag write's mtime (deterministic post-retag state) and stub
    the free-space precondition (the retag's own check and the unit
    precheck's)."""
    monkeypatch.setattr(retag_mod, "write_fields", _pinning_write_fields)
    monkeypatch.setattr(retag_mod, "require_free", lambda path, needed, reserve=None: None)
    monkeypatch.setattr(unit_precheck_mod, "require_free", lambda path, needed, reserve=None: None)


def _open_migrated(db_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_dir / "library.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db_dir / "library.db", db_dir / "backups", NOW)
    return conn


class EditCrashEnv:
    """A library with two audio files (``a/<n>.mp3``, copies of the silence
    fixture) and a confirmed 2-unit edit batch: per unit ``i`` a planned
    retag step (set ``artist`` to ``New Artist <n+1>``) followed by a
    planned move step to ``b/<n+1>.mp3``; plus a queued ``batch`` job.

    The retag step captures the pre-edit precondition (the row's size,
    mtime and version); the move step captures the post-retag state (the
    precomputed tagged size, the pinned mtime, version + 1).
    """

    def __init__(self, base: Path) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        (self.work_dir / "db").mkdir(parents=True)
        (self.work_dir / "tmp").mkdir(parents=True)
        self.purge_dir.mkdir(parents=True)
        self.conn = _open_migrated(self.work_dir / "db")
        (self.root / "a").mkdir(parents=True)
        (self.root / "b").mkdir(parents=True)
        self.srcs: list[str] = []
        self.dsts: list[str] = []
        self.afters: list[dict[str, object]] = []
        self.originals: list[bytes] = []
        self.tagged: list[bytes] = []
        self.tagged_sizes: list[int] = []
        self.audio_hashes: list[str] = []
        self.fids: list[int] = []
        for i in range(2):
            rel = f"a/{i + 1}.mp3"
            src = self.root / rel
            shutil.copyfile(FIXTURES / "silence.mp3", src)
            st = src.stat()
            self.conn.execute(
                _INSERT,
                (rel, path_key(rel), rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
            )
            self.conn.commit()
            self.fids.append(
                int(
                    self.conn.execute(
                        "SELECT file_id FROM files WHERE path = ?", (rel,)
                    ).fetchone()[0]
                )
            )
            self.audio_hashes.append(audio_hash(src, "mp3")[0])
            self.conn.execute(
                "UPDATE files SET audio_hash = ?, hash_kind = 'audio', "
                "hash_size = ?, hash_mtime_ns = ? WHERE file_id = ?",
                (self.audio_hashes[i], st.st_size, st.st_mtime_ns, self.fids[i]),
            )
            self.conn.commit()
            after = {"artist": f"New Artist {i + 1}"}
            data, size = _tagged_probe(src, "mp3", after)
            self.srcs.append(rel)
            self.dsts.append(f"b/{i + 1}.mp3")
            self.afters.append(after)
            self.originals.append(src.read_bytes())
            self.tagged.append(data)
            self.tagged_sizes.append(size)
        self.oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        self.batch_id = self.oplog.create_batch("edit", "edit crash batch test", "{}")
        for i in range(2):
            row = self.conn.execute(
                "SELECT size, mtime_ns, row_version FROM files WHERE file_id = ?",
                (self.fids[i],),
            ).fetchone()
            version = int(row["row_version"])
            self.oplog.add_op(
                self.batch_id,
                self.fids[i],
                unit_seq=i,
                step_seq=0,
                kind="retag",
                expect=(self.srcs[i], int(row["size"]), int(row["mtime_ns"]), version),
                params=plan_retag_params(
                    op_id=i * 10 + 1,
                    path=self.srcs[i],
                    before={},
                    after=self.afters[i],
                    expect_audio_hash=self.audio_hashes[i],
                    parked=self.srcs[i],
                ),
            )
            self.oplog.add_op(
                self.batch_id,
                self.fids[i],
                unit_seq=i,
                step_seq=1,
                kind="move",
                expect=(self.srcs[i], self.tagged_sizes[i], PIN_NS, version + 1),
                params=plan_move_params(self.srcs[i], self.dsts[i], f"m{i}"),
            )
        self.repo = JobsRepo(self.conn, lambda: NOW)
        self.job_id = self.repo.enqueue("batch", self.batch_id)
        self.job = self.repo.get(self.job_id)
        assert self.job is not None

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


def _assert_file_shape(env: EditCrashEnv, i: int) -> None:
    """One file's at-rest shape after crash, recovery and the restart:
    either both changes (row at the new path), or only the retag (row keeps
    the original path), or neither (row and file as found).  The op states
    must agree with the shape."""
    src, dst = env.srcs[i], env.dsts[i]
    row = env.conn.execute(
        "SELECT path, artist, row_version, status FROM files WHERE file_id = ?",
        (env.fids[i],),
    ).fetchone()
    ops = {
        r[0]: r[1]
        for r in env.conn.execute(
            "SELECT kind, state FROM operations WHERE batch_id = ? AND file_id = ?",
            (env.batch_id, env.fids[i]),
        )
    }
    assert set(ops) == {"retag", "move"}
    at_src = env.root / src
    at_dst = env.root / dst
    parked = env.purge_dir / src
    src_data = at_src.read_bytes() if at_src.is_file() else None
    dst_data = at_dst.read_bytes() if at_dst.is_file() else None
    parked_data = parked.read_bytes() if parked.is_file() else None
    new_artist = f"New Artist {i + 1}"
    if row["path"] == dst and row["artist"] == new_artist:
        shape = "both"
    elif row["path"] == src and row["artist"] == new_artist:
        shape = "retag-only"
    elif row["path"] == src and row["artist"] == "a" and int(row["row_version"]) == 1:
        shape = "neither"
    else:
        raise AssertionError(
            f"unit {i}: row in no consistent shape: path={row['path']!r} "
            f"artist={row['artist']!r} version={row['row_version']}"
        )
    if shape == "both":
        assert dst_data == env.tagged[i], f"unit {i}: the file at {dst} is not the re-tagged copy"
        assert src_data is None
        assert parked_data == env.originals[i]
        assert (ops["retag"], ops["move"]) == ("committed", "committed")
        assert row["status"] == "present"
    elif shape == "retag-only":
        assert src_data == env.tagged[i], f"unit {i}: the file at {src} is not the re-tagged copy"
        assert dst_data is None
        assert parked_data == env.originals[i]
        assert ops["retag"] == "committed"
        assert ops["move"] in ("failed", "skipped")
        assert row["status"] == "present"
    else:  # neither
        assert src_data == env.originals[i], f"unit {i}: the file at {src} was modified"
        assert dst_data is None
        assert parked_data is None, f"unit {i}: the original parked although nothing committed"
        assert ops["retag"] in ("failed", "skipped")
        assert ops["move"] in ("failed", "skipped")
        assert int(row["row_version"]) == 1
        assert row["status"] in ("present", "changed")


def test_crash_matrix_over_two_unit_edit_batch(tmp_path: Path, pinned: None) -> None:
    # The starting content is known: every file we create is a copy of the
    # fixture, and the tag write is deterministic for identical input bytes.
    seed = EditCrashEnv(tmp_path / "seed")
    original = Counter({hashlib.sha256(data).hexdigest(): 1 for data in seed.originals})
    n = count_calls(seed.run, RealFs())
    points = [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]
    assert points, "the edit batch must make at least one fs call"

    for crash_at, when in points:
        env = EditCrashEnv(tmp_path / f"crash-{crash_at}-{when}")
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            env.run(fault)
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        # Recovery on a fresh engine against the real filesystem.
        ctx = env.ctx(RealFs())
        report = recover_all(ctx)
        # An injected crash is a call-boundary cut, never a doubled entry, so
        # every surviving active op must be repaired into a safe state, not
        # left for a human.
        assert report.needs_attention == ()
        assert_consistent(
            env.root,
            env.conn,
            extra_dirs=(env.purge_dir, env.work_dir),
            original=original,
            purge_dir=env.purge_dir,
        )
        # The restart: the batch is still 'running', so re-running it
        # finishes the units the crash left untouched and settles the row.
        run_batch(env.batch_id, ctx, env.job_ctx())
        # No op is left non-terminal: nothing in flight, nothing for a human.
        states = [
            r[0]
            for r in env.conn.execute(
                "SELECT state FROM operations WHERE batch_id = ?", (env.batch_id,)
            )
        ]
        assert all(s in TERMINAL for s in states)
        assert "needs_attention" not in states
        # Every file has either both changes, or only the retag (the original
        # path recorded), or neither.
        for i in range(2):
            _assert_file_shape(env, i)
        assert_consistent(
            env.root,
            env.conn,
            extra_dirs=(env.purge_dir, env.work_dir),
            original=original,
            purge_dir=env.purge_dir,
        )
        # A second recovery pass is a no-op: the library is already at rest, so
        # it is still consistent and still has nothing in flight.
        second = recover_all(env.ctx(RealFs()))
        assert (second.committed, second.failed, second.needs_attention) == (0, 0, ())
        assert_consistent(
            env.root,
            env.conn,
            extra_dirs=(env.purge_dir, env.work_dir),
            original=original,
            purge_dir=env.purge_dir,
        )
