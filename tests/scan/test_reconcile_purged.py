"""Tests for the parked (purged-original) row in the scan (organize_music-2yq).

A committed purge move (a move whose ``params['dst_root']`` is ``'purge'``)
parks the file in the purge folder mirroring its relative path, and the row
takes the parked representation: ``status='gone'``, ``path`` and ``path_key``
NULL (the row yields the library's collision key, invariant I1, so a new
library file at the same relative path can be ``discovered``), ``last_path``
keeps the relative path and ``purged_at`` is set.

With that representation the next scan must not flip the row to ``missing``
(the purge folder is never walked), must never give the row a ``returned`` /
``changed`` / ``moved_externally`` action, and a new library file at the
parked relative path is ``discovered`` -- applying that action inserts a fresh
row without violating the unique ``path_key`` index.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.files_scan import apply as apply_action
from organize_music.fsops.protocol import RealFs
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params, run_move
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.paths import path_key
from organize_music.scan.reconcile import Action, DiskEntry, diff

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


class PurgeEnv:
    """One on-disk library file, a migrated DB and a committed-able purge move.

    ``rel`` is the file's relative path; the planned op is the mirrored shape
    (``src == dst == rel`` with ``dst_root='purge'``) that ``plan_art``
    persists for a purged unit.
    """

    def __init__(
        self,
        base: Path,
        rel: str = "a/one.mp3",
        content: bytes = b"purged-content",
    ) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        self.rel = rel
        db_dir = base / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        self.purge_dir.mkdir(parents=True, exist_ok=True)
        path = db_dir / "library.db"
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        migrate(conn, path, db_dir / "backups", NOW)
        self.conn = conn
        src = self.root / rel
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(content)
        st = src.stat()
        fid = conn.execute(
            _INSERT,
            (rel, path_key(rel), rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
        ).lastrowid
        self.file_id = int(fid)
        self.size = st.st_size
        self.mtime_ns = st.st_mtime_ns
        conn.commit()
        repo = OplogRepo(conn, mirror=lambda r: None, clock=lambda: NOW)
        batch = repo.create_batch("rename", "move", "{}")
        params = plan_move_params(rel, rel, op_id_hint="1")
        params["dst_root"] = "purge"
        self.op_id = repo.add_op(
            batch,
            self.file_id,
            unit_seq=0,
            step_seq=0,
            kind="move",
            expect=(rel, self.size, self.mtime_ns, 1),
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

    def run(self, fs: RealFs) -> object:
        oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        return run_move(oplog.get(self.op_id), self.ctx(fs))

    def row(self) -> object:
        return FilesRepo(self.conn).get(self.file_id)


def test_purged_original_row_not_marked_missing(tmp_path: Path) -> None:
    """A committed purge move parks the row; an empty library walk takes no action.

    Fails before the fix: the committed row was ``status='present'`` with the
    mirrored path/key, so ``diff([], [row])`` produced ``missing`` and the
    next scan listed the purged original on the Drift page.
    """
    env = PurgeEnv(tmp_path / "case")
    out = env.run(RealFs())
    assert out.state == "committed"
    # The file is parked under the purge folder mirroring the relative path.
    assert (env.purge_dir / env.rel).is_file()
    # The row is in the parked representation: gone status, yielded path_key,
    # the relative path recorded in last_path, and the purged_at marker set.
    row = env.row()
    assert row.status == "gone"
    assert row.path is None
    assert row.path_key is None
    assert row.last_path == env.rel
    assert row.purged_at == NOW
    # The next scan: the purge folder is never walked, so the row's key is
    # absent from the library walk; the parked row must not be flipped to
    # 'missing' (nothing breaks, PLAN 6.9).
    assert diff([], [row]) == []


def test_library_file_at_parked_key_is_discovered(tmp_path: Path) -> None:
    """A new library file at the parked relative path is 'discovered'.

    The parked row yielded its path_key, so the entry is not paired with the
    row (no reassignment) and applying the discovered action inserts a fresh
    row without violating the unique path_key index.
    """
    env = PurgeEnv(tmp_path / "case")
    env.run(RealFs())
    row = env.row()
    assert row.path_key is None  # the parked row yielded the key
    # A brand-new file (different content) at the same relative path; the
    # parked file itself sits under the purge folder. The source folder was
    # cleaned up after the move, so recreate it first (as a re-add would).
    new = env.root / env.rel
    new.parent.mkdir(parents=True, exist_ok=True)
    new.write_bytes(b"brand-new-different-content")
    st = new.stat()
    entry = DiskEntry(path=env.rel, size=st.st_size, mtime_ns=st.st_mtime_ns, kind="audio")
    actions = diff([entry], [row])
    assert actions == [Action("discovered", None, entry)]
    # Applying the action inserts a fresh row at the key the parked row
    # yielded; no IntegrityError, no reassignment of the parked row.
    apply_action(env.conn, actions[0], None, NOW)
    env.conn.commit()
    fresh = env.conn.execute(
        "SELECT file_id, status, path, path_key FROM files WHERE path_key = ?",
        (path_key(env.rel),),
    ).fetchone()
    assert fresh is not None
    assert fresh["file_id"] != env.file_id
    assert fresh["status"] == "present"
    assert fresh["path"] == env.rel
    parked = env.conn.execute(
        "SELECT path, path_key, last_path, status, purged_at FROM files WHERE file_id = ?",
        (env.file_id,),
    ).fetchone()
    assert parked["path"] is None
    assert parked["path_key"] is None
    assert parked["last_path"] == env.rel
    assert parked["status"] == "gone"
    assert parked["purged_at"] == NOW


def test_parked_row_takes_no_action_kind(tmp_path: Path) -> None:
    """A parked row never takes returned/changed/moved_externally actions.

    An unmatched entry of the same size and kind would be a
    ``moved_externally`` match for a vanishing present or missing row; a
    parked row is not a candidate, so the entry is ``discovered``.
    """
    env = PurgeEnv(tmp_path / "case")
    env.run(RealFs())
    row = env.row()
    assert row.purged_at == NOW
    disk = [DiskEntry(path="z/relocated.mp3", size=env.size, mtime_ns=1_700, kind="audio")]
    actions = diff(disk, [row])
    assert actions == [Action("discovered", None, disk[0])]
