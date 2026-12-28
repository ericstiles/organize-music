"""Tests for the move op's ``purge`` destination root (organize_music-dnl.10.1).

``run_move`` resolves a move's destination under the library root by default.
A move whose ``params['dst_root']`` is ``'purge'`` instead lands under the purge
directory: the destination is validated by ``paths.resolve_target`` against the
purge directory, so a target that would escape it is refused with the
bad-target code (``INVALID_INPUT``) and touches nothing. Every other ``dst_root``
(the default ``'library'``, or an absent key) behaves exactly as before.

The final section covers crash recovery of a purge move
(organize_music-71d): a purged original (``src == dst``, the shape ``plan_art``
persists) that crashes at either side of its rename must be repaired into one
of the two safe states library moves end in -- rolled back (file at the source,
row present) or completed (file in the purge folder, row parked: gone status,
yielded path_key, the mirrored path in last_path, purged_at set).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash

from organize_music.db import migrate
from organize_music.fsops.protocol import RealFs
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params, run_move
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.ops.recover import RecoveryReport, recover_all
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


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _migrated(db_dir: Path) -> sqlite3.Connection:
    path = db_dir / "library.db"
    conn = _open_conn(path)
    migrate(conn, path, db_dir / "backups", NOW)
    return conn


class MoveEnv:
    """One on-disk library, a migrated DB and a planned move op.

    ``dst_root`` is the value the op's ``params['dst_root']`` carries: ``'purge'``
    for a purge move, ``'library'`` for the default, or ``None`` to omit the key
    entirely (a move "without dst_root").
    """

    def __init__(
        self,
        root: Path,
        work_dir: Path,
        purge_dir: Path,
        src_rel: str,
        dst_rel: str,
        content: bytes,
        dst_root: str | None,
    ) -> None:
        self.root = root
        self.work_dir = work_dir
        self.purge_dir = purge_dir
        self.src_rel = src_rel
        self.dst_rel = dst_rel
        self.content = content
        self.dst_root = dst_root
        db_dir = work_dir / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        purge_dir.mkdir(parents=True, exist_ok=True)
        self.conn = _migrated(db_dir)
        src = root / src_rel
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(content)
        st = src.stat()
        fid = self.conn.execute(
            _INSERT,
            (src_rel, path_key(src_rel), src_rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
        ).lastrowid
        self.file_id = int(fid)
        self.size = st.st_size
        self.mtime_ns = st.st_mtime_ns
        self.conn.commit()
        self.op_id = self._make_op()

    def _make_op(self) -> int:
        repo = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        batch = repo.create_batch("rename", "move", "{}")
        params = plan_move_params(self.src_rel, self.dst_rel, op_id_hint="1")
        if self.dst_root is None:
            params.pop("dst_root")  # a move without a dst_root key
        else:
            params["dst_root"] = self.dst_root
        return repo.add_op(
            batch,
            self.file_id,
            unit_seq=0,
            step_seq=0,
            kind="move",
            expect=(self.src_rel, self.size, self.mtime_ns, 1),
            params=params,
        )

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

    def files_status(self) -> str | None:
        row = self.conn.execute(
            "SELECT status FROM files WHERE file_id = ?", (self.file_id,)
        ).fetchone()
        return row[0] if row is not None else None


def build_env(
    base: Path, src_rel: str, dst_rel: str, content: bytes, dst_root: str | None
) -> MoveEnv:
    """A fresh library, DB and planned op under ``base`` (isolated per call)."""
    return MoveEnv(
        base / "root", base / "work", base / "purge", src_rel, dst_rel, content, dst_root
    )


def get_op(env: MoveEnv) -> object:
    return OplogRepo(env.conn, mirror=lambda r: None, clock=lambda: NOW).get(env.op_id)


class _RecordingFs(RealFs):
    """A RealFs that records the arguments of its ``same_device`` calls."""

    def __init__(self) -> None:
        self.device_args: list[list[Path]] = []

    def same_device(self, *paths: Path) -> bool:
        self.device_args.append(list(paths))
        return super().same_device(*paths)


def _paths_outside(base: Path, skip_sub: Path) -> set[str]:
    """Relative file and directory paths under ``base`` outside ``skip_sub``.

    Snapshot this before and after a move to prove the tool created nothing
    above the purge directory.
    """
    skip_rel = skip_sub.relative_to(base)
    out: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(base):
        for name in [*dirnames, *filenames]:
            full = (Path(dirpath) / name).relative_to(base)
            if not full.is_relative_to(skip_rel):
                out.add(str(full))
    return out


# --------------------------------------------------------------------------- #
# purge: the move lands under the purge directory
# --------------------------------------------------------------------------- #


def test_purge_move_lands_under_purge_dir(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "one.mp3", b"purge-content", dst_root="purge")
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "committed"
    # The file landed under the purge directory, not the library.
    assert (env.purge_dir / "one.mp3").is_file()
    assert (env.purge_dir / "one.mp3").read_bytes() == b"purge-content"
    # Gone from its source, and never dropped into the library root.
    assert not (env.root / "a/one.mp3").exists()
    assert not (env.root / "one.mp3").exists()
    # The row is parked: the relative path is recorded in last_path, the
    # path_key is yielded, the status is 'gone' and purged_at is set.
    row = env.conn.execute(
        "SELECT path, path_key, last_path, status, purged_at, row_version "
        "FROM files WHERE file_id = ?",
        (env.file_id,),
    ).fetchone()
    assert row["path"] is None
    assert row["path_key"] is None
    assert row["last_path"] == "one.mp3"
    assert row["status"] == "gone"
    assert row["purged_at"] == NOW
    assert int(row["row_version"]) == 2


def test_purge_move_into_a_new_subfolder_of_purge(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "sub/one.mp3", b"nested-purge", dst_root="purge")
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "committed"
    # The missing purge subfolder is created and the file lands inside it.
    assert (env.purge_dir / "sub/one.mp3").is_file()
    assert (env.purge_dir / "sub/one.mp3").read_bytes() == b"nested-purge"
    assert not (env.root / "sub/one.mp3").exists()
    # The row is parked against the mirrored path under the subfolder.
    row = env.conn.execute(
        "SELECT path, last_path, status, purged_at FROM files WHERE file_id = ?",
        (env.file_id,),
    ).fetchone()
    assert row["path"] is None
    assert row["last_path"] == "sub/one.mp3"
    assert row["status"] == "gone"
    assert row["purged_at"] == NOW


# --------------------------------------------------------------------------- #
# purge: a target that escapes the purge directory is refused, nothing touched
# --------------------------------------------------------------------------- #


def test_purge_target_that_escapes_is_refused_and_touches_nothing(tmp_path: Path) -> None:
    # A destination that climbs out of the purge directory (one level above it).
    env = build_env(tmp_path, "a/one.mp3", "../evil.mp3", b"escape-content", dst_root="purge")
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INVALID_INPUT"
    # Nothing was touched: the source is intact and unmarked...
    assert (env.root / "a/one.mp3").read_bytes() == b"escape-content"
    assert env.files_status() == "present"
    # ...and no file escaped outside the purge directory.
    assert not (tmp_path / "evil.mp3").exists()
    assert not (env.purge_dir / "evil.mp3").exists()


def test_purge_absolute_target_is_refused_and_touches_nothing(tmp_path: Path) -> None:
    # An absolute destination cannot be joined under the purge directory.
    env = build_env(tmp_path, "a/one.mp3", "/tmp/abs-escape.mp3", b"abs-escape", dst_root="purge")
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INVALID_INPUT"
    assert (env.root / "a/one.mp3").read_bytes() == b"abs-escape"
    assert not Path("/tmp/abs-escape.mp3").exists()


# --------------------------------------------------------------------------- #
# purge directory: what the tool may and may not create around it
# --------------------------------------------------------------------------- #


def test_purge_move_purge_dir_present_creates_only_subfolders_below(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "sub/one.mp3", b"present-purge", dst_root="purge")
    fs = _RecordingFs()
    before = _paths_outside(tmp_path, env.purge_dir)
    out = run_move(get_op(env), env.ctx(fs))
    assert out.state == "committed"
    assert (env.purge_dir / "sub/one.mp3").read_bytes() == b"present-purge"
    # created_dirs names only the subfolders below the purge directory.
    assert out.params["created_dirs"] == [str(env.purge_dir / "sub")]
    # Nothing was created above the purge directory.
    assert _paths_outside(tmp_path, env.purge_dir) <= before
    # The device check never compares against a directory above the base.
    for args in fs.device_args:
        assert args[1].is_relative_to(env.purge_dir)


def test_purge_move_with_missing_purge_dir_creates_nothing_above_it(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "sub/one.mp3", b"missing-purge", dst_root="purge")
    # The purge directory is missing, and one of its parents is too: the tool
    # must never create the purge directory or that parent for a purge move.
    shutil.rmtree(env.purge_dir)
    env.purge_dir = tmp_path / "elsewhere" / "purge"
    fs = _RecordingFs()
    before = _paths_outside(tmp_path, env.purge_dir)
    with pytest.raises(OSError):
        run_move(get_op(env), env.ctx(fs))
    # The missing base (and its parent) was never created...
    assert not (tmp_path / "elsewhere").exists()
    # ...and nothing new appeared outside the purge subtree.
    assert _paths_outside(tmp_path, env.purge_dir) <= before
    # The source is intact and the row is unmarked; the op is left in
    # 'intent' so a retry after the directory is restored can finish it.
    assert (env.root / "a/one.mp3").read_bytes() == b"missing-purge"
    assert env.files_status() == "present"
    assert get_op(env).state == "intent"
    # The device check never compares against a directory above the base.
    for args in fs.device_args:
        assert args[1].is_relative_to(env.purge_dir)


# --------------------------------------------------------------------------- #
# unchanged: a move without a purge dst_root behaves exactly as before
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dst_root", ["library", None], ids=["library", "absent"])
def test_move_without_purge_dst_root_unchanged(tmp_path: Path, dst_root: str | None) -> None:
    env = build_env(tmp_path, "a/one.mp3", "a/new/one.mp3", b"stays-in-library", dst_root)
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "committed"
    # The destination is under the library root, exactly as a normal move.
    assert (env.root / "a/new/one.mp3").is_file()
    assert (env.root / "a/new/one.mp3").read_bytes() == b"stays-in-library"
    assert not (env.root / "a/one.mp3").exists()
    # Nothing leaked into the purge directory.
    assert not (env.purge_dir / "one.mp3").exists()
    row = env.conn.execute(
        "SELECT path, row_version FROM files WHERE file_id = ?", (env.file_id,)
    ).fetchone()
    assert row["path"] == "a/new/one.mp3"
    assert int(row["row_version"]) == 2


# --------------------------------------------------------------------------- #
# crash recovery of a purge move (organize_music-71d)
# --------------------------------------------------------------------------- #
#
# A purged original is a purge move whose destination mirrors its source
# (``src == dst`` under the purge directory, the shape ``plan_art`` persists
# for a purged unit).  A crash at either side of its rename must be repaired
# into one of the two safe states library moves end in: rolled back (file at
# the source, row present) or completed (file in the purge folder, row in the
# parked representation: gone status, yielded path_key, the relative path in
# last_path, purged_at set).


# The FsOps method surface a wrapper may intercept (mirrors the names
# ``support.faulty_fs`` dispatches).
_FS_SURFACE = frozenset(
    {
        "rename_noreplace",
        "fsync_file",
        "fsync_dir",
        "mkdir_one",
        "rmdir_if_empty",
        "copy_new",
        "discard_temp",
        "entry_exists",
        "same_device",
    }
)


class _SpyFs:
    """An :class:`FsOps`-shaped wrapper that records each call's name.

    Forwards every call to a :class:`RealFs` and appends the call's name to
    ``names``, so a crash test can target a specific call (the rename) by
    number without hard-coding the call sequence.
    """

    def __init__(self) -> None:
        self.inner = RealFs()
        self.names: list[str] = []

    def __getattr__(self, name: str) -> Callable[..., object]:
        if name not in _FS_SURFACE:
            raise AttributeError(name)

        def call(*args: object, **kwargs: object) -> object:
            self.names.append(name)
            return getattr(self.inner, name)(*args, **kwargs)

        return call


def _rename_call_index(base: Path, rel: str) -> int:
    """The 1-based index of the ``rename_noreplace`` call in a purged original.

    A throwaway env runs the same move against a name-recording wrapper, so the
    index stays correct if the call sequence ever changes shape.
    """
    env = build_env(base, rel, rel, b"seed", dst_root="purge")
    spy = _SpyFs()
    run_move(get_op(env), env.ctx(spy))
    assert spy.names.count("rename_noreplace") == 1
    return spy.names.index("rename_noreplace") + 1


def _state_snapshot(env: MoveEnv) -> tuple[tuple[tuple[object, ...], ...], ...]:
    """The oplog and files tables as comparable tuples (a no-op check)."""
    ops = env.conn.execute("SELECT * FROM operations ORDER BY op_id").fetchall()
    files = env.conn.execute("SELECT * FROM files ORDER BY file_id").fetchall()
    return (tuple(tuple(r) for r in ops), tuple(tuple(r) for r in files))


def test_purge_original_crashing_after_the_rename_recovers(tmp_path: Path) -> None:
    """A crash right after the rename: recovery completes the move."""
    rel = "Artist/Album/01 Track.mp3"
    env = build_env(tmp_path / "case", rel, rel, b"purge-crash", dst_root="purge")
    rename_at = _rename_call_index(tmp_path / "seed", rel)
    fault = FaultyFs(RealFs(), crash_at=rename_at, when="after")
    try:
        run_move(get_op(env), env.ctx(fault))
    except SimulatedCrash:
        pass
    # The rename persisted, the durable write after it did not: the file is in
    # the purge folder and the op is still 'intent'.
    assert get_op(env).state == "intent"
    assert (env.purge_dir / rel).read_bytes() == b"purge-crash"
    assert not (env.root / rel).exists()

    report = recover_all(env.ctx(RealFs()))
    # One consistent state: the move is committed and the row is parked the
    # way run_move commits a finished purge move (gone status, yielded
    # path_key, the mirrored path in last_path, purged_at set).
    assert get_op(env).state == "committed"
    assert report == RecoveryReport(committed=1, failed=0, needs_attention=())
    row = env.conn.execute(
        "SELECT path, path_key, last_path, status, purged_at, row_version "
        "FROM files WHERE file_id = ?",
        (env.file_id,),
    ).fetchone()
    assert row["path"] is None
    assert row["path_key"] is None
    assert row["last_path"] == rel
    assert row["status"] == "gone"
    assert row["purged_at"] == NOW
    assert int(row["row_version"]) == 2

    # A second recover_all pass changes nothing: the library is at rest.
    before = _state_snapshot(env)
    recover_all(env.ctx(RealFs()))
    assert _state_snapshot(env) == before


def test_purge_original_crashing_before_the_rename_rolls_back(tmp_path: Path) -> None:
    """A crash before the rename: recovery rolls back, the row stays present."""
    rel = "Artist/Album/01 Track.mp3"
    env = build_env(tmp_path / "case", rel, rel, b"purge-rollback", dst_root="purge")
    rename_at = _rename_call_index(tmp_path / "seed", rel)
    fault = FaultyFs(RealFs(), crash_at=rename_at, when="before")
    try:
        run_move(get_op(env), env.ctx(fault))
    except SimulatedCrash:
        pass
    # The rename never happened: the file is at the source, the op is 'intent'.
    assert get_op(env).state == "intent"
    assert (env.root / rel).read_bytes() == b"purge-rollback"

    report = recover_all(env.ctx(RealFs()))
    # Rolled back: the op failed without touching the row; the file stays at the
    # source and the row stays 'present'.
    assert get_op(env).state == "failed"
    assert get_op(env).error_code == "INTERRUPTED"
    assert report == RecoveryReport(committed=0, failed=1, needs_attention=())
    assert (env.root / rel).read_bytes() == b"purge-rollback"
    assert env.files_status() == "present"
    row = env.conn.execute(
        "SELECT path, row_version, purged_at FROM files WHERE file_id = ?", (env.file_id,)
    ).fetchone()
    assert row["path"] == rel
    # The rollback touched the row's path only through the precondition check;
    # it never parked the row.
    assert row["purged_at"] is None
    assert int(row["row_version"]) == 1
    # Nothing was left behind in the purge folder.
    assert not (env.purge_dir / rel).exists()
    assert not (env.purge_dir / "Artist").exists()
