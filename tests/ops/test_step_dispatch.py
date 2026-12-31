"""Tests for the batch runner's per-step dispatch (organize_music-mau.15).

``run_step`` dispatches one planned op to the runner of its kind
(``'retag'`` -> :func:`organize_music.ops.retag.run_retag`,
``'move'`` -> :func:`organize_music.ops.move.run_move`) and maps a raised
error the same way the runner's former ``_run_step`` did: ``OSError``
through :func:`organize_music.fsops.errno_map.from_oserror`,
``DestinationExists`` as ``COLLISION``, ``UnsupportedPlatform`` as
``UNSUPPORTED_PLATFORM``.  An unknown kind raises ``ValueError``.
"""

from __future__ import annotations

import errno
import sqlite3
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.fsops.primitives import DestinationExists, UnsupportedPlatform
from organize_music.fsops.protocol import RealFs
from organize_music.ops import step_dispatch
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import Operation, OplogRepo
from organize_music.paths import path_key

NOW = "2026-03-01T00:00:00Z"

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


def _open_migrated(db_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_dir / "library.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db_dir / "library.db", db_dir / "backups", NOW)
    return conn


class MoveEnv:
    """One library file ``a/1.mp3``, one batch and one planned move op
    (``a/1.mp3`` -> ``b/1.mp3``), plus the real context to run steps in."""

    def __init__(self, base: Path) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        (self.work_dir / "db").mkdir(parents=True)
        self.conn = _open_migrated(self.work_dir / "db")
        (self.root / "a").mkdir(parents=True)
        (self.root / "b").mkdir(parents=True)
        src = self.root / "a/1.mp3"
        src.write_bytes(b"audio-content-1")
        st = src.stat()
        fid = self.conn.execute(
            _INSERT,
            (
                "a/1.mp3",
                path_key("a/1.mp3"),
                "a/1.mp3",
                st.st_size,
                st.st_mtime_ns,
                "mp3",
                NOW,
                NOW,
            ),
        ).lastrowid
        self.file_id = int(fid)
        self.conn.commit()
        self.oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        self.batch_id = self.oplog.create_batch("rename", "step dispatch test", "{}")
        self.op_id = self.oplog.add_op(
            self.batch_id,
            self.file_id,
            unit_seq=0,
            step_seq=0,
            kind="move",
            expect=("a/1.mp3", int(st.st_size), int(st.st_mtime_ns), 1),
            params=plan_move_params("a/1.mp3", "b/1.mp3", "0"),
        )

    def ctx(self, fs: RealFs) -> OpContext:
        return OpContext(
            root=self.root,
            work_dir=self.work_dir,
            purge_dir=self.purge_dir,
            fs=fs,
            oplog=self.oplog,
            conn=self.conn,
            clock=lambda: NOW,
        )


def test_unknown_kind_raises_value_error(tmp_path: Path) -> None:
    env = MoveEnv(tmp_path)
    bogus = Operation(
        op_id=999,
        batch_id=env.batch_id,
        file_id=env.file_id,
        unit_seq=0,
        step_seq=0,
        kind="bogus",
        state="planned",
        expect_path="a/1.mp3",
        expect_size=17,
        expect_mtime_ns=1,
        expect_row_version=1,
        params={},
        error_code=None,
    )
    with pytest.raises(ValueError, match="bogus"):
        step_dispatch.run_step(env.ctx(RealFs()), bogus)


def test_move_op_dispatches_to_run_move_and_commits(tmp_path: Path) -> None:
    env = MoveEnv(tmp_path)
    state, code = step_dispatch.run_step(env.ctx(RealFs()), env.oplog.get(env.op_id))
    assert (state, code) == ("committed", None)
    assert (env.root / "b/1.mp3").is_file()
    assert not (env.root / "a/1.mp3").exists()


def test_retag_op_dispatches_to_run_retag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = MoveEnv(tmp_path)
    retag_id = env.oplog.add_op(
        env.batch_id,
        env.file_id,
        unit_seq=0,
        step_seq=1,
        kind="retag",
        expect=("a/1.mp3", 17, 1, 1),
        params={},
    )
    seen: list[int] = []

    def fake_run_retag(op: Operation, ctx: OpContext) -> Operation:
        seen.append(op.op_id)
        # Drive the op through the legal retag chain to its terminal state,
        # as run_retag does.
        for to in ("intent", "staged", "parked", "applied", "committed"):
            op = env.oplog.transition(op.op_id, to)
        return op

    monkeypatch.setattr(step_dispatch, "run_retag", fake_run_retag)
    state, code = step_dispatch.run_step(env.ctx(RealFs()), env.oplog.get(retag_id))
    assert (state, code) == ("committed", None)
    assert seen == [retag_id]


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (OSError(errno.EIO, "simulated disk error"), "IO_ERROR"),
        (DestinationExists("destination already exists: b/1.mp3"), "COLLISION"),
        (UnsupportedPlatform("no-replace rename unavailable"), "UNSUPPORTED_PLATFORM"),
    ],
)
def test_move_error_mapping_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception, code: str
) -> None:
    """One case per mapped exception: the op is left durable and
    non-terminal (for startup recovery) and the same code is returned as
    the runner's former ``_run_step`` produced."""
    env = MoveEnv(tmp_path)

    def raise_exc(op: Operation, ctx: OpContext) -> Operation:
        raise exc

    monkeypatch.setattr(step_dispatch, "run_move", raise_exc)
    state, got = step_dispatch.run_step(env.ctx(RealFs()), env.oplog.get(env.op_id))
    assert (state, got) == ("planned", code)
    # The op was left for recovery and the file untouched.
    assert env.oplog.get(env.op_id).state == "planned"
    assert (env.root / "a/1.mp3").read_bytes() == b"audio-content-1"


def test_raised_error_after_a_terminal_op_counts_the_ops_own_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = MoveEnv(tmp_path)
    real = step_dispatch.run_move

    def flaky_run_move(op: Operation, ctx: OpContext) -> Operation:
        real(op, ctx)
        raise OSError(errno.EIO, "raised after the op committed")

    monkeypatch.setattr(step_dispatch, "run_move", flaky_run_move)
    state, code = step_dispatch.run_step(env.ctx(RealFs()), env.oplog.get(env.op_id))
    # The op committed before the raise, so its own terminal state wins.
    assert (state, code) == ("committed", None)
