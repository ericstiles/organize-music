"""Tests for the unit precheck (organize_music-mau.16).

PLAN §6.4 (Units): "All preconditions, collision checks, and space checks
for a unit run before its first disk change. A unit that fails before its
first change is ``failed`` with nothing touched."
:func:`organize_music.ops.unit_precheck.precheck_unit` is the pre-run half
of that promise: before a unit's first step it checks the first step
against the precondition it captured (the only step whose ``expect_*``
describes the library as it is now -- a later step's ``expect_*``
describes the state the earlier steps of the same unit produce) and the
free space for the whole unit at once (the largest size any one step
needs, plus the PLAN §6.3 reserve).  The check writes nothing: no file,
no database row, no operation transition.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

import organize_music.ops.unit_precheck as unit_precheck
from organize_music.db import migrate
from organize_music.errors import USER_MESSAGE, AppError, ErrorCode
from organize_music.fsops.protocol import RealFs
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import Operation, OplogRepo
from organize_music.ops.retag import plan_retag_params
from organize_music.paths import path_key

NOW = "2026-03-01T00:00:00Z"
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


def _open_migrated(db_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_dir / "library.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db_dir / "library.db", db_dir / "backups", NOW)
    return conn


def _out_of_space(path: Path, needed: int, reserve: int | None = None) -> None:
    raise AppError(
        code=ErrorCode.OUT_OF_SPACE,
        message=USER_MESSAGE[ErrorCode.OUT_OF_SPACE],
        detail=f"test: free space refused for {needed} bytes",
    )


class PreEnv:
    """A library of two audio files with one edit batch: unit 0 is the
    edit shape (a planned retag step followed by a planned move step that
    captures the POST-retag state) and unit 1 is a move-only unit. Every
    captured precondition matches the fresh on-disk state, so in a fresh
    env every unit may start.

    ``mirror`` records every operation transition the environment makes,
    so a test can assert the precheck caused none of them.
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
        self.rows: dict[str, sqlite3.Row] = {}
        for i in (1, 2):
            rel = f"a/{i}.mp3"
            src = self.root / rel
            shutil.copyfile(FIXTURES / "silence.mp3", src)
            st = src.stat()
            self.conn.execute(
                _INSERT, (rel, path_key(rel), rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW)
            )
            self.conn.commit()
            self.rows[rel] = self.conn.execute(
                "SELECT * FROM files WHERE path = ?", (rel,)
            ).fetchone()
        self.mirror: list[dict[str, object]] = []
        self.oplog = OplogRepo(self.conn, mirror=self.mirror.append, clock=lambda: NOW)
        self.batch_id = self.oplog.create_batch("edit", "precheck test", "{}")
        row = self.rows["a/1.mp3"]
        self.oplog.add_op(
            self.batch_id,
            int(row["file_id"]),
            unit_seq=0,
            step_seq=0,
            kind="retag",
            expect=(
                str(row["path"]),
                int(row["size"]),
                int(row["mtime_ns"]),
                int(row["row_version"]),
            ),
            params=plan_retag_params(
                op_id=11,
                path=str(row["path"]),
                before={},
                after={"artist": "New Artist 1"},
                expect_audio_hash="hD",
                parked=str(row["path"]),
            ),
        )
        # The move step captures the POST-retag state (the tagged size and
        # mtime, the version the retag's commit will bump to): it is not
        # verifiable before the retag runs.
        self.oplog.add_op(
            self.batch_id,
            int(row["file_id"]),
            unit_seq=0,
            step_seq=1,
            kind="move",
            expect=(
                str(row["path"]),
                int(row["size"]) + 5,
                int(row["mtime_ns"]) + 1,
                int(row["row_version"]) + 1,
            ),
            params=plan_move_params(str(row["path"]), "b/1.mp3", "m0"),
        )
        row2 = self.rows["a/2.mp3"]
        self.oplog.add_op(
            self.batch_id,
            int(row2["file_id"]),
            unit_seq=1,
            step_seq=0,
            kind="move",
            expect=(
                str(row2["path"]),
                int(row2["size"]),
                int(row2["mtime_ns"]),
                int(row2["row_version"]),
            ),
            params=plan_move_params(str(row2["path"]), "b/2.mp3", "m1"),
        )

    def ctx(self) -> OpContext:
        return OpContext(
            root=self.root,
            work_dir=self.work_dir,
            purge_dir=self.purge_dir,
            fs=RealFs(),
            oplog=self.oplog,
            conn=self.conn,
            clock=lambda: NOW,
        )

    def unit_ops(self, unit_seq: int) -> list[Operation]:
        rows = self.conn.execute(
            "SELECT op_id FROM operations WHERE batch_id = ? AND unit_seq = ? "
            "AND state = 'planned' ORDER BY step_seq",
            (self.batch_id, unit_seq),
        ).fetchall()
        return [self.oplog.get(int(r["op_id"])) for r in rows]

    def snapshot(self) -> dict[str, object]:
        """Everything the precheck must leave alone: both tables, the files'
        bytes and mtimes, the work and purge trees, and the mirror."""
        return {
            "files": [tuple(r) for r in self.conn.execute("SELECT * FROM files ORDER BY file_id")],
            "operations": [
                tuple(r) for r in self.conn.execute("SELECT * FROM operations ORDER BY op_id")
            ],
            "bytes": tuple((self.root / rel).read_bytes() for rel in sorted(self.rows)),
            "mtimes": tuple((self.root / rel).stat().st_mtime_ns for rel in sorted(self.rows)),
            "work_tree": sorted(
                (str(p.relative_to(self.work_dir)), p.stat().st_size, p.stat().st_mtime_ns)
                for p in self.work_dir.rglob("*")
                if p.is_file()
            ),
            "purge_tree": sorted(
                (str(p.relative_to(self.purge_dir)), p.stat().st_size, p.stat().st_mtime_ns)
                for p in self.purge_dir.rglob("*")
                if p.is_file()
            ),
            "mirror": list(self.mirror),
        }


def test_returns_none_when_all_steps_may_run(tmp_path: Path) -> None:
    env = PreEnv(tmp_path)
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(0)) is None
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(1)) is None


def test_returns_code_of_first_failing_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = PreEnv(tmp_path)
    # Unit 0's first step (its retag) no longer matches what it captured:
    # the file was rewritten on disk (size and mtime changed).
    path = env.root / "a/1.mp3"
    path.write_bytes(path.read_bytes() + b"extra-bytes")
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(0)) == "PRECONDITION_FAILED"
    # The other unit is unaffected.
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(1)) is None

    # A fresh env whose space check fails: the code is OUT_OF_SPACE
    # (every precondition still holds).
    env2 = PreEnv(tmp_path / "2")
    monkeypatch.setattr(unit_precheck, "require_free", _out_of_space)
    assert unit_precheck.precheck_unit(env2.ctx(), env2.unit_ops(0)) == "OUT_OF_SPACE"
    assert unit_precheck.precheck_unit(env2.ctx(), env2.unit_ops(1)) == "OUT_OF_SPACE"
    # The first step's precondition is checked before the space: a unit
    # whose first step is broken reports PRECONDITION_FAILED even while
    # the disk is "full".
    p2 = env2.root / "a/2.mp3"
    p2.write_bytes(p2.read_bytes() + b"x")
    assert unit_precheck.precheck_unit(env2.ctx(), env2.unit_ops(1)) == "PRECONDITION_FAILED"


def test_free_space_checked_once_per_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = PreEnv(tmp_path)
    calls: list[tuple[Path, int]] = []

    def spy(path: Path, needed: int, reserve: int | None = None) -> None:
        calls.append((path, needed))

    monkeypatch.setattr(unit_precheck, "require_free", spy)
    unit_precheck.precheck_unit(env.ctx(), env.unit_ops(0))
    unit_precheck.precheck_unit(env.ctx(), env.unit_ops(1))
    # Exactly one space check per unit, against the work volume, with the
    # largest size any one step of the unit needs.
    assert len(calls) == 2
    row1, row2 = env.rows["a/1.mp3"], env.rows["a/2.mp3"]
    assert calls[0][0] == env.work_dir
    assert calls[0][1] == max(int(row1["size"]), int(row1["size"]) + 5)
    assert calls[1][0] == env.work_dir
    assert calls[1][1] == int(row2["size"])


def test_missing_work_dir_skips_the_space_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A move-only unit whose environment has no work directory at all (the
    # handler's test layout): the space check is skipped, a broken
    # precondition is still caught, and a refusing space check is never
    # consulted.
    env = PreEnv(tmp_path)
    db_dir = env.work_dir / "db"
    shutil.move(db_dir, tmp_path / "db")  # the database out of the work dir
    shutil.rmtree(env.work_dir)
    calls: list[int] = []

    def refusing(path: Path, needed: int, reserve: int | None = None) -> None:
        calls.append(needed)
        raise AppError(
            code=ErrorCode.OUT_OF_SPACE,
            message=USER_MESSAGE[ErrorCode.OUT_OF_SPACE],
            detail="must not be called: no work directory",
        )

    monkeypatch.setattr(unit_precheck, "require_free", refusing)
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(1)) is None
    assert calls == []
    p2 = env.root / "a/2.mp3"
    p2.write_bytes(p2.read_bytes() + b"x")
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(1)) == "PRECONDITION_FAILED"
    assert calls == []


def test_check_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = PreEnv(tmp_path)
    before = env.snapshot()
    monkeypatch.setattr(unit_precheck, "require_free", _out_of_space)
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(0)) == "OUT_OF_SPACE"
    assert unit_precheck.precheck_unit(env.ctx(), env.unit_ops(1)) == "OUT_OF_SPACE"
    assert env.snapshot() == before
    assert env.mirror == []  # no operation transitions at all

    # The same holds when the precondition itself fails: snapshot AFTER the
    # deliberate change, so the precheck must leave that change alone too.
    env2 = PreEnv(tmp_path / "2")
    p2 = env2.root / "a/2.mp3"
    p2.write_bytes(p2.read_bytes() + b"changed")
    before2 = env2.snapshot()
    assert unit_precheck.precheck_unit(env2.ctx(), env2.unit_ops(1)) == "PRECONDITION_FAILED"
    assert env2.snapshot() == before2
    assert env2.mirror == []
