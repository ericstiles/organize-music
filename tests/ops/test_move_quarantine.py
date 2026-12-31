"""Tests for the move op's ``quarantine`` destination root (organize_music-cpc.1).

``run_move`` resolves a move's destination under the library root by default.
A move whose ``params['dst_root']`` is ``'quarantine'`` instead lands under the
configured quarantine directory -- an allowed second root on the same device
(plan C4, section 6.2) -- with the same state table, collision checks and
crash recovery as library and purge moves: a quarantined row is parked exactly
like a purged row (gone status, yielded path_key, the mirrored path in
last_path, purged_at set).

The destination is validated by ``paths.resolve_target`` against the quarantine
directory, so a target that would escape it is refused with the bad-target code
(``INVALID_INPUT``) and touches nothing. A context without a configured
quarantine directory (``quarantine_dir=None``) fails the op with ``INTERNAL``
before any disk action. Every other ``dst_root`` (the default ``'library'``, or
``'purge'``) behaves exactly as before.

The final section covers crash recovery of a quarantine move, mirroring the
purge crash matrix (organize_music-71d): a quarantined original (``src ==
dst``, the shape the quarantine planner persists) that crashes at either side
of its rename must be repaired into one of the two safe states library moves
end in -- rolled back (file at the source, row present) or completed (file in
the quarantine folder, row parked).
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

    ``dst_root`` is the value the op's ``params['dst_root']`` carries:
    ``'quarantine'`` for a quarantine move, ``'library'`` for the default, or
    ``None`` to omit the key entirely (a move "without dst_root").
    ``quarantine_dir`` is the configured quarantine directory (created when
    present; ``None`` models an unconfigured one).
    """

    def __init__(
        self,
        root: Path,
        work_dir: Path,
        purge_dir: Path,
        quarantine_dir: Path | None,
        src_rel: str,
        dst_rel: str,
        content: bytes,
        dst_root: str | None,
    ) -> None:
        self.root = root
        self.work_dir = work_dir
        self.purge_dir = purge_dir
        self.quarantine_dir = quarantine_dir
        self.src_rel = src_rel
        self.dst_rel = dst_rel
        self.content = content
        self.dst_root = dst_root
        db_dir = work_dir / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        purge_dir.mkdir(parents=True, exist_ok=True)
        if quarantine_dir is not None:
            quarantine_dir.mkdir(parents=True, exist_ok=True)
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
            quarantine_dir=self.quarantine_dir,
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
        base / "root",
        base / "work",
        base / "purge",
        base / "quarantine",
        src_rel,
        dst_rel,
        content,
        dst_root,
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
    above the quarantine directory.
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
# quarantine: the move lands under the quarantine directory
# --------------------------------------------------------------------------- #


def test_quarantine_move_lands_under_quarantine_dir(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "one.mp3", b"quarantine-content", dst_root="quarantine")
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "committed"
    # The file landed under the quarantine directory, not the library.
    assert (env.quarantine_dir / "one.mp3").is_file()
    assert (env.quarantine_dir / "one.mp3").read_bytes() == b"quarantine-content"
    # Gone from its source, and never dropped into the library root or the
    # purge directory.
    assert not (env.root / "a/one.mp3").exists()
    assert not (env.root / "one.mp3").exists()
    assert not (env.purge_dir / "one.mp3").exists()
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


def test_quarantine_move_into_a_new_subfolder_of_quarantine(tmp_path: Path) -> None:
    env = build_env(
        tmp_path, "a/one.mp3", "sub/one.mp3", b"nested-quarantine", dst_root="quarantine"
    )
    fs = _RecordingFs()
    before = _paths_outside(tmp_path, env.quarantine_dir)
    out = run_move(get_op(env), env.ctx(fs))
    assert out.state == "committed"
    # The missing quarantine subfolder is created and the file lands inside it.
    assert (env.quarantine_dir / "sub/one.mp3").is_file()
    assert (env.quarantine_dir / "sub/one.mp3").read_bytes() == b"nested-quarantine"
    assert not (env.root / "sub/one.mp3").exists()
    assert not (env.purge_dir / "sub/one.mp3").exists()
    # The row is parked against the mirrored path under the subfolder.
    row = env.conn.execute(
        "SELECT path, last_path, status, purged_at FROM files WHERE file_id = ?",
        (env.file_id,),
    ).fetchone()
    assert row["path"] is None
    assert row["last_path"] == "sub/one.mp3"
    assert row["status"] == "gone"
    assert row["purged_at"] == NOW
    # created_dirs names only the subfolders below the quarantine base.
    assert out.params["created_dirs"] == [str(env.quarantine_dir / "sub")]
    # Nothing was created above the quarantine base.
    assert _paths_outside(tmp_path, env.quarantine_dir) <= before
    # The device check never compares against a directory above the base.
    for args in fs.device_args:
        assert args[1].is_relative_to(env.quarantine_dir)


# --------------------------------------------------------------------------- #
# quarantine: a target that escapes the quarantine directory is refused
# --------------------------------------------------------------------------- #


def test_quarantine_target_that_escapes_is_refused_and_touches_nothing(tmp_path: Path) -> None:
    # A destination that climbs out of the quarantine directory (one level above it).
    env = build_env(
        tmp_path, "a/one.mp3", "../evil.mp3", b"q-escape-content", dst_root="quarantine"
    )
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INVALID_INPUT"
    # Nothing was touched: the source is intact and unmarked...
    assert (env.root / "a/one.mp3").read_bytes() == b"q-escape-content"
    assert env.files_status() == "present"
    # ...and no file escaped outside the quarantine directory.
    assert not (tmp_path / "evil.mp3").exists()
    assert not (env.quarantine_dir / "evil.mp3").exists()


def test_quarantine_absolute_target_is_refused_and_touches_nothing(tmp_path: Path) -> None:
    # An absolute destination cannot be joined under the quarantine directory.
    env = build_env(
        tmp_path, "a/one.mp3", "/tmp/om-q-abs-escape.mp3", b"q-abs-escape", dst_root="quarantine"
    )
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INVALID_INPUT"
    assert (env.root / "a/one.mp3").read_bytes() == b"q-abs-escape"
    assert not Path("/tmp/om-q-abs-escape.mp3").exists()


# --------------------------------------------------------------------------- #
# quarantine: a taken destination (in the DB or on disk) fails, nothing moved
# --------------------------------------------------------------------------- #


def test_quarantine_dst_taken_in_db(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "one.mp3", b"q-src-bytes", dst_root="quarantine")
    # A different row already owns the destination's collision key.
    env.conn.execute(
        "INSERT INTO files (path, path_key, last_path, status, kind, size, mtime_ns, ext, "
        "row_version, first_seen_at, updated_at, artist_src, album_artist_src, album_src, "
        "title_src, track_number_src, disc_number_src, year_src, genre_src) "
        "VALUES (?, ?, ?, 'present', 'audio', 1, 1, 'mp3', 1, ?, ?, 'missing', 'missing', "
        "'missing', 'missing', 'missing', 'missing', 'missing', 'missing')",
        ("one.mp3", path_key("one.mp3"), "one.mp3", NOW, NOW),
    )
    env.conn.commit()

    out = run_move(get_op(env), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "COLLISION"
    # The source is untouched; nothing was created in the quarantine directory.
    assert (env.root / "a/one.mp3").read_bytes() == b"q-src-bytes"
    assert not (env.quarantine_dir / "one.mp3").exists()


def test_quarantine_dst_taken_on_disk(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "one.mp3", b"q-src-bytes", dst_root="quarantine")
    dst = env.quarantine_dir / "one.mp3"
    dst.write_bytes(b"someone-elses-bytes")

    out = run_move(get_op(env), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "COLLISION"
    # Neither file was touched.
    assert (env.root / "a/one.mp3").read_bytes() == b"q-src-bytes"
    assert dst.read_bytes() == b"someone-elses-bytes"


# --------------------------------------------------------------------------- #
# quarantine directory: what the tool may and may not create around it
# --------------------------------------------------------------------------- #


def test_quarantine_with_missing_quarantine_dir_creates_nothing_above(tmp_path: Path) -> None:
    env = build_env(
        tmp_path, "a/one.mp3", "sub/one.mp3", b"missing-quarantine", dst_root="quarantine"
    )
    # The quarantine directory is missing, and one of its parents is too: the
    # tool must never create the quarantine directory or that parent.
    shutil.rmtree(env.quarantine_dir)
    env.quarantine_dir = tmp_path / "elsewhere" / "quarantine"
    fs = _RecordingFs()
    before = _paths_outside(tmp_path, env.quarantine_dir)
    with pytest.raises(OSError):
        run_move(get_op(env), env.ctx(fs))
    # The missing base (and its parent) was never created...
    assert not (tmp_path / "elsewhere").exists()
    # ...and nothing new appeared outside the quarantine subtree.
    assert _paths_outside(tmp_path, env.quarantine_dir) <= before
    # The source is intact and the row is unmarked; the op is left in
    # 'intent' so a retry after the directory is restored can finish it.
    assert (env.root / "a/one.mp3").read_bytes() == b"missing-quarantine"
    assert env.files_status() == "present"
    assert get_op(env).state == "intent"
    # The device check never compares against a directory above the base.
    for args in fs.device_args:
        assert args[1].is_relative_to(env.quarantine_dir)


# --------------------------------------------------------------------------- #
# quarantine: no configured quarantine directory -> the op fails INTERNAL
# --------------------------------------------------------------------------- #


def test_quarantine_unconfigured_ctx_fails_internal(tmp_path: Path) -> None:
    env = build_env(tmp_path, "a/one.mp3", "one.mp3", b"no-quarantine-cfg", dst_root="quarantine")
    # The context has no configured quarantine directory.
    env.quarantine_dir = None
    out = run_move(get_op(env), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INTERNAL"
    # No disk change: the source is intact, the row unmarked, nothing created.
    assert (env.root / "a/one.mp3").read_bytes() == b"no-quarantine-cfg"
    assert env.files_status() == "present"
    assert list((tmp_path / "quarantine").iterdir()) == []


# --------------------------------------------------------------------------- #
# crash recovery of a quarantine move (mirrors test_move_purge.py, 71d)
# --------------------------------------------------------------------------- #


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
    """The 1-based index of the ``rename_noreplace`` call in a quarantined
    original (a throwaway env against a name-recording wrapper)."""
    env = build_env(base, rel, rel, b"seed", dst_root="quarantine")
    spy = _SpyFs()
    run_move(get_op(env), env.ctx(spy))
    assert spy.names.count("rename_noreplace") == 1
    return spy.names.index("rename_noreplace") + 1


def _state_snapshot(env: MoveEnv) -> tuple[tuple[tuple[object, ...], ...], ...]:
    """The oplog and files tables as comparable tuples (a no-op check)."""
    ops = env.conn.execute("SELECT * FROM operations ORDER BY op_id").fetchall()
    files = env.conn.execute("SELECT * FROM files ORDER BY file_id").fetchall()
    return (tuple(tuple(r) for r in ops), tuple(tuple(r) for r in files))


def test_quarantine_move_crashing_after_the_rename_recovers(tmp_path: Path) -> None:
    """A crash right after the rename: recovery completes the move."""
    rel = "Artist/Album/01 Track.mp3"
    env = build_env(tmp_path / "case", rel, rel, b"q-crash", dst_root="quarantine")
    rename_at = _rename_call_index(tmp_path / "seed", rel)
    fault = FaultyFs(RealFs(), crash_at=rename_at, when="after")
    try:
        run_move(get_op(env), env.ctx(fault))
    except SimulatedCrash:
        pass
    # The rename persisted, the durable write after it did not: the file is in
    # the quarantine folder and the op is still 'intent'.
    assert get_op(env).state == "intent"
    assert (env.quarantine_dir / rel).read_bytes() == b"q-crash"
    assert not (env.root / rel).exists()

    report = recover_all(env.ctx(RealFs()))
    # One consistent state: the move is committed and the row is parked (gone
    # status, yielded path_key, the mirrored path in last_path, purged_at set).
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


def test_quarantine_move_crashing_before_the_rename_rolls_back(tmp_path: Path) -> None:
    """A crash before the rename: recovery rolls back, the row stays present."""
    rel = "Artist/Album/01 Track.mp3"
    env = build_env(tmp_path / "case", rel, rel, b"q-rollback", dst_root="quarantine")
    rename_at = _rename_call_index(tmp_path / "seed", rel)
    fault = FaultyFs(RealFs(), crash_at=rename_at, when="before")
    try:
        run_move(get_op(env), env.ctx(fault))
    except SimulatedCrash:
        pass
    # The rename never happened: the file is at the source, the op is 'intent'.
    assert get_op(env).state == "intent"
    assert (env.root / rel).read_bytes() == b"q-rollback"

    report = recover_all(env.ctx(RealFs()))
    # Rolled back: the op failed without touching the row; the file stays at
    # the source and the row stays 'present'.
    assert get_op(env).state == "failed"
    assert get_op(env).error_code == "INTERRUPTED"
    assert report == RecoveryReport(committed=0, failed=1, needs_attention=())
    assert (env.root / rel).read_bytes() == b"q-rollback"
    assert env.files_status() == "present"
    row = env.conn.execute(
        "SELECT path, row_version, purged_at FROM files WHERE file_id = ?", (env.file_id,)
    ).fetchone()
    assert row["path"] == rel
    # The rollback touched the row's path only through the precondition check;
    # it never parked the row.
    assert row["purged_at"] is None
    assert int(row["row_version"]) == 1
    # Nothing was left behind in the quarantine folder.
    assert not (env.quarantine_dir / rel).exists()
    assert not (env.quarantine_dir / "Artist").exists()
