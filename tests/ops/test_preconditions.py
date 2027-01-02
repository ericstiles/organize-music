"""Tests for the shared precondition predicate (organize_music-ugp).

The §6.2/§6.3 check that the file and its ``files`` row still match the
precondition the op captured has historically existed in three copies
(the inline check in ``move._planned``, the named
``retag._precondition_holds``, and the inline move check in
``unit_precheck._first_step_precondition``).  This module pins that the
consolidated ``preconditions.precondition_holds`` and all three call
sites agree on a battery of crafted fixtures: for every fixture the
verdict must be the same whether the check runs from the helper, from
the move op's ``_planned`` step, or from the unit precheck.  The
per-site behaviour pins live in their own suites (test_move.py,
test_retag.py, test_unit_precheck.py); this module pins only the
agreement between them.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.fsops.protocol import RealFs
from organize_music.ops import move
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import Operation, OplogRepo
from organize_music.ops.preconditions import precondition_holds
from organize_music.ops.unit_precheck import precheck_unit
from organize_music.paths import path_key

NOW = "2026-03-01T00:00:00Z"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SRC = "a/1.mp3"
DST = "b/1.mp3"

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


class Env:
    """A one-file library with one ``files`` row and one planned move op
    that captured the fresh on-disk state of that row.

    ``case`` mutates the fresh state in exactly one dimension after the
    precondition was captured (see ``CASES``): a crafted
    (file bytes/mtime, files row) fixture.  A fresh env is built per
    case so all three sites under test observe the same state.
    """

    def __init__(self, base: Path, case: str) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        (self.work_dir / "db").mkdir(parents=True)
        (self.work_dir / "tmp").mkdir(parents=True)
        self.purge_dir.mkdir(parents=True)
        (self.root / "a").mkdir(parents=True)
        self.conn = _open_migrated(self.work_dir / "db")
        src = self.root / SRC
        shutil.copyfile(FIXTURES / "silence.mp3", src)
        st = src.stat()
        self.conn.execute(
            _INSERT, (SRC, path_key(SRC), SRC, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW)
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM files WHERE path = ?", (SRC,)).fetchone()
        self.file_id = int(row["file_id"])
        self.mirror: list[dict[str, object]] = []
        self.oplog = OplogRepo(self.conn, mirror=self.mirror.append, clock=lambda: NOW)
        self.batch_id = self.oplog.create_batch("edit", "precondition agreement", "{}")
        self.op_id = self.oplog.add_op(
            self.batch_id,
            self.file_id,
            unit_seq=0,
            step_seq=0,
            kind="move",
            expect=(SRC, st.st_size, st.st_mtime_ns, int(row["row_version"])),
            params=plan_move_params(SRC, DST, "m0"),
        )
        self._apply(case)

    def _apply(self, case: str) -> None:
        """Stale the captured precondition in exactly one dimension."""
        path = self.root / SRC
        if case == "matching":
            return
        if case == "size-changed":
            path.write_bytes(path.read_bytes() + b"extra-bytes")
        elif case == "mtime-changed":
            captured = path.stat().st_mtime_ns
            path.write_bytes(path.read_bytes())  # same size, new mtime
            os.utime(path, ns=(path.stat().st_atime_ns, captured + 1_000_000_000))
        elif case == "row-version-changed":
            self.conn.execute(
                "UPDATE files SET row_version = row_version + 1 WHERE file_id = ?",
                (self.file_id,),
            )
            self.conn.commit()
        elif case == "status-not-present":
            self.conn.execute(
                "UPDATE files SET status = 'missing' WHERE file_id = ?", (self.file_id,)
            )
            self.conn.commit()
        elif case == "row-missing":
            # The op references the row (foreign key), so the library
            # connection (FK enforced) cannot delete it out from under
            # the op: a raw connection with FK enforcement off simulates
            # the row having vanished, and the check must fail closed.
            raw = sqlite3.connect(self.work_dir / "db" / "library.db")
            raw.execute("PRAGMA foreign_keys=OFF")
            raw.execute("DELETE FROM files WHERE file_id = ?", (self.file_id,))
            raw.commit()
            raw.close()
        elif case == "file-missing":
            path.unlink()
        else:
            raise AssertionError(f"unknown fixture case: {case!r}")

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

    def op(self) -> Operation:
        return self.oplog.get(self.op_id)


CASES = [
    "matching",
    "size-changed",
    "mtime-changed",
    "row-version-changed",
    "status-not-present",
    "row-missing",
    "file-missing",
]


@pytest.mark.parametrize("case", CASES)
def test_helper_and_sites_agree(tmp_path: Path, case: str) -> None:
    """All three sites give the same verdict on the same crafted state.

    Only the ``matching`` fixture holds; every other fixture must fail
    closed at every site.  The helper and the unit precheck are
    read-only; the move op's ``_planned`` step is the only writer (a
    failed precondition flips the row to 'changed'), so it runs last.
    """
    env = Env(tmp_path, case)
    ctx = env.ctx()
    op = env.op()
    holds = case == "matching"

    helper_verdict = precondition_holds(ctx, op)
    precheck_code = precheck_unit(ctx, [op])
    planned = move._planned(op, ctx)

    assert helper_verdict is holds
    if holds:
        assert planned.state == "intent"
        assert planned.error_code is None
        assert precheck_code is None
    else:
        assert planned.state == "failed"
        assert planned.error_code == "PRECONDITION_FAILED"
        assert precheck_code == "PRECONDITION_FAILED"
