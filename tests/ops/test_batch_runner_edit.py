"""Tests for the batch runner on edit batches (organize_music-mau.15).

An edit batch (PLAN §6.4 units) mixes retag and move steps for each file:
the runner must dispatch every step by its kind (``retag`` ->
:func:`organize_music.ops.retag.run_retag`, ``move`` ->
:func:`organize_music.ops.move.run_move`) and report a unit ``partial``
when its retag committed but the following move failed.

The retag swaps a re-tagged copy in at the library path, so the move step's
precondition is the POST-retag state: the tagged size and mtime and the row
version bumped by the retag's commit.  The mtime is not predictable (the tag
write re-saves the copy), so these tests pin it: a patched
``write_fields`` applies the real tag write and then ``utime``s the copy to
``PIN_NS``, and the tagged size is precomputed the same way (a mediafile
save is deterministic for identical input bytes).  The free-space
precondition is stubbed as in ``tests/ops/test_retag.py``.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest

import organize_music.ops.retag as retag_mod
import organize_music.ops.unit_precheck as unit_precheck_mod
from organize_music.audiohash import audio_hash
from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.errors import USER_MESSAGE, AppError, ErrorCode
from organize_music.fsops.protocol import RealFs
from organize_music.jobs.worker import JobContext
from organize_music.ops.batch_runner import BatchResult, run_batch
from organize_music.ops.context import OpContext
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.ops.retag import plan_retag_params
from organize_music.paths import path_key
from organize_music.tags.writer import read_fields, write_fields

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


def _open_migrated(db_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_dir / "library.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db_dir / "library.db", db_dir / "backups", NOW)
    return conn


def _pinning_write_fields(path: Path, ext: str, changes: object) -> None:
    """The real tag write, with the result's mtime pinned to ``PIN_NS``."""
    write_fields(path, ext, changes)  # type: ignore[arg-type]
    os.utime(path, ns=(PIN_NS, PIN_NS))


def _tagged_size(src: Path, ext: str, after: dict[str, object]) -> int:
    """The size a copy of ``src`` has after the same tag write.

    A mediafile save is deterministic for identical input bytes and
    identical changes, so the precomputed size equals what ``run_retag``
    produces for the same file.
    """
    scratch = src.with_name(f"tagged-probe-{src.name}")
    shutil.copyfile(src, scratch)
    write_fields(scratch, ext, after)
    size = scratch.stat().st_size
    scratch.unlink()
    return size


class EditEnv:
    """A library of ``units`` files ``a/<n>.mp3`` (copies of the silence
    fixture) and a confirmed edit batch: per unit ``i`` a planned retag step
    (set ``artist`` to ``New Artist <n+1>``) followed by a planned move step
    to ``b/<n+1>.mp3``.

    The retag step captures the pre-edit precondition (the row's size,
    mtime and version); the move step captures the post-retag state (the
    precomputed tagged size, the pinned mtime, version + 1).
    """

    def __init__(self, base: Path, units: int = 3) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        (self.work_dir / "db").mkdir(parents=True)
        (self.work_dir / "tmp").mkdir(parents=True)
        self.purge_dir.mkdir(parents=True)
        self.conn = _open_migrated(self.work_dir / "db")
        (self.root / "a").mkdir(parents=True)
        (self.root / "b").mkdir(parents=True)
        self.afters: list[dict[str, object]] = []
        self.tagged_sizes: list[int] = []
        self.audio_hashes: list[str] = []
        for i in range(units):
            rel = f"a/{i + 1}.mp3"
            src = self.root / rel
            shutil.copyfile(FIXTURES / "silence.mp3", src)
            st = src.stat()
            self.conn.execute(
                _INSERT,
                (rel, path_key(rel), rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
            )
            self.conn.commit()
            digest, _kind = audio_hash(src, "mp3")
            self.audio_hashes.append(digest)
            self.conn.execute(
                "UPDATE files SET audio_hash = ?, hash_kind = 'audio', "
                "hash_size = ?, hash_mtime_ns = ? WHERE path = ?",
                (digest, st.st_size, st.st_mtime_ns, rel),
            )
            self.conn.commit()
            after = {"artist": f"New Artist {i + 1}"}
            self.afters.append(after)
            self.tagged_sizes.append(_tagged_size(src, "mp3", after))
        self.oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        self.batch_id = self.oplog.create_batch("edit", "edit batch test", "{}")
        self.retag_ids: list[int] = []
        self.move_ids: list[int] = []
        for i in range(units):
            rel = f"a/{i + 1}.mp3"
            row = self.conn.execute(
                "SELECT file_id, size, mtime_ns, row_version FROM files WHERE path = ?",
                (rel,),
            ).fetchone()
            self.retag_ids.append(
                self.oplog.add_op(
                    self.batch_id,
                    int(row["file_id"]),
                    unit_seq=i,
                    step_seq=0,
                    kind="retag",
                    expect=(rel, int(row["size"]), int(row["mtime_ns"]), int(row["row_version"])),
                    params=plan_retag_params(
                        op_id=i * 10 + 1,
                        path=rel,
                        before={},
                        after=self.afters[i],
                        expect_audio_hash=self.audio_hashes[i],
                        parked=rel,
                    ),
                )
            )
            self.move_ids.append(
                self.oplog.add_op(
                    self.batch_id,
                    int(row["file_id"]),
                    unit_seq=i,
                    step_seq=1,
                    kind="move",
                    expect=(rel, self.tagged_sizes[i], PIN_NS, int(row["row_version"]) + 1),
                    params=plan_move_params(rel, f"b/{i + 1}.mp3", f"m{i}"),
                )
            )
        self.repo = JobsRepo(self.conn, lambda: NOW)
        self.job_id = self.repo.enqueue("batch", self.batch_id)
        self.job = self.repo.get(self.job_id)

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

    def job_ctx(self) -> JobContext:
        return JobContext(self.job, self.conn, self.repo)

    def batch(self) -> sqlite3.Row:
        return self.conn.execute(
            "SELECT * FROM batches WHERE batch_id = ?", (self.batch_id,)
        ).fetchone()

    def ops(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT unit_seq, step_seq, kind, state, error_code FROM operations "
            "WHERE batch_id = ? ORDER BY unit_seq, step_seq",
            (self.batch_id,),
        ).fetchall()

    def holds(self, rel: str, content: bytes) -> bool:
        path = self.root / rel
        return path.is_file() and path.read_bytes() == content


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the tag write's mtime (deterministic post-retag state) and stub
    the free-space precondition (as ``tests/ops/test_retag.py`` does)."""
    monkeypatch.setattr(retag_mod, "write_fields", _pinning_write_fields)
    monkeypatch.setattr(retag_mod, "require_free", lambda path, needed, reserve=None: None)


def test_three_file_edit_batch_commits_retag_then_move_per_file(
    tmp_path: Path, pinned: None
) -> None:
    env = EditEnv(tmp_path)
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=3, failed=0, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        3,
        3,
        0,
        0,
    )
    assert [(op["kind"], op["state"]) for op in env.ops()] == [
        ("retag", "committed"),
        ("move", "committed"),
    ] * 3
    for i in range(3):
        dst = f"b/{i + 1}.mp3"
        src = f"a/{i + 1}.mp3"
        # The re-tagged copy was swapped in and then moved to the new path.
        assert (env.root / dst).is_file()
        assert read_fields(env.root / dst)["artist"] == f"New Artist {i + 1}"
        assert not (env.root / src).exists()
        # The original is parked in the purge folder, mirroring the path.
        assert (env.purge_dir / src).is_file()
        # The row follows the file: new path, tag-sourced artist, the
        # version bumped once by the retag and once by the move.
        row = env.conn.execute("SELECT * FROM files WHERE path = ?", (dst,)).fetchone()
        assert row["artist"] == f"New Artist {i + 1}"
        assert row["artist_src"] == "tag"
        assert int(row["row_version"]) == 3
        assert row["status"] == "present"


def test_move_collision_after_committed_retag_marks_unit_partial(
    tmp_path: Path, pinned: None
) -> None:
    env = EditEnv(tmp_path)
    # Unit 1's move destination already exists on disk (unit_seq 1 = file 2).
    (env.root / "b/2.mp3").write_bytes(b"someone-elses-bytes")
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=2, failed=1, skipped=0, partial=(1,), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        3,
        2,
        1,
        0,
    )
    ops = env.ops()
    # Unit 1 (unit_seq 1): the retag stayed committed, the move failed
    # COLLISION and never replaced the occupied destination.
    assert (ops[2]["kind"], ops[2]["state"], ops[2]["error_code"]) == (
        "retag",
        "committed",
        None,
    )
    assert (ops[3]["kind"], ops[3]["state"], ops[3]["error_code"]) == (
        "move",
        "failed",
        "COLLISION",
    )
    assert read_fields(env.root / "a/2.mp3")["artist"] == "New Artist 2"
    assert env.holds("b/2.mp3", b"someone-elses-bytes")
    # The following unit still ran: both of its steps committed.
    assert (ops[4]["kind"], ops[4]["state"]) == ("retag", "committed")
    assert (ops[5]["kind"], ops[5]["state"]) == ("move", "committed")
    assert read_fields(env.root / "b/3.mp3")["artist"] == "New Artist 3"
    # And the first unit committed end to end.
    assert (ops[0]["state"], ops[1]["state"]) == ("committed", "committed")
    assert read_fields(env.root / "b/1.mp3")["artist"] == "New Artist 1"


def test_unit_precondition_failure_before_any_change_is_failed_and_untouched(
    tmp_path: Path, pinned: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit whose first step no longer matches its precondition is
    ``failed`` with nothing touched: the unit's file and tags are
    byte-identical afterwards and its ops are ``skipped`` (mau.16)."""
    env = EditEnv(tmp_path)
    # Keep the test hermetic: the free-space check is a separate concern
    # (covered by the out-of-space test below and test_unit_precheck).
    monkeypatch.setattr(unit_precheck_mod, "require_free", lambda path, needed, reserve=None: None)
    path2 = env.root / "a/2.mp3"
    original = path2.read_bytes()
    st = path2.stat()
    # Unit 1 (unit_seq 1) no longer matches the precondition its retag step
    # captured: its bytes changed on disk (size and mtime both differ).
    path2.write_bytes(original + b"changed-on-disk")
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=2, failed=1, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        3,
        2,
        1,
        0,
    )
    ops = env.ops()
    # Units 0 and 2 committed end to end.
    assert (ops[0]["kind"], ops[0]["state"]) == ("retag", "committed")
    assert (ops[1]["kind"], ops[1]["state"]) == ("move", "committed")
    # Unit 1's ops are skipped (nothing was attempted) with no error code
    # recorded: the unit failed at the precheck, not in a step.
    assert (ops[2]["kind"], ops[2]["state"], ops[2]["error_code"]) == ("retag", "skipped", None)
    assert (ops[3]["kind"], ops[3]["state"], ops[3]["error_code"]) == ("move", "skipped", None)
    # The unit's file is byte-identical: the changed bytes remain, no tag
    # write happened, nothing was parked, no temp copy was left, and the
    # row is untouched.
    assert path2.read_bytes() == original + b"changed-on-disk"
    assert not (env.purge_dir / "a/2.mp3").exists()
    assert list((env.work_dir / "tmp").rglob("*")) == []
    row = env.conn.execute(
        "SELECT size, mtime_ns, row_version, status FROM files WHERE path = ?",
        ("a/2.mp3",),
    ).fetchone()
    assert (
        int(row["size"]),
        int(row["mtime_ns"]),
        int(row["row_version"]),
        row["status"],
    ) == (st.st_size, st.st_mtime_ns, 1, "present")


def test_out_of_space_before_unit_two_stops_batch_and_skips_rest(
    tmp_path: Path, pinned: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The precheck's space check fails on the second unit: unit 1 commits,
    unit 2 is ``failed`` with nothing touched, the batch stops with
    OUT_OF_SPACE and the rest is skipped (mau.16)."""
    env = EditEnv(tmp_path)
    fixture_bytes = (FIXTURES / "silence.mp3").read_bytes()
    precheck_calls: list[int] = []

    def flaky(path: Path, needed: int, reserve: int | None = None) -> None:
        precheck_calls.append(needed)
        if len(precheck_calls) == 2:  # the precheck of the second unit
            raise AppError(
                code=ErrorCode.OUT_OF_SPACE,
                message=USER_MESSAGE[ErrorCode.OUT_OF_SPACE],
                detail="test: the disk is full",
            )

    monkeypatch.setattr(unit_precheck_mod, "require_free", flaky)
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(
        succeeded=1, failed=1, skipped=1, partial=(), stopped_by="OUT_OF_SPACE"
    )
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "stopped",
        3,
        1,
        1,
        1,
    )
    # Unit 0 committed; units 1 and 2 were never attempted.
    assert [(op["kind"], op["state"]) for op in env.ops()] == [
        ("retag", "committed"),
        ("move", "committed"),
        ("retag", "skipped"),
        ("move", "skipped"),
        ("retag", "skipped"),
        ("move", "skipped"),
    ]
    # The space check ran once per attempted unit: the stopped batch never
    # reaches the third unit's check.
    assert len(precheck_calls) == 2
    # Unit 0's file moved, re-tagged, and its original parked as usual.
    assert read_fields(env.root / "b/1.mp3")["artist"] == "New Artist 1"
    assert not (env.root / "a/1.mp3").exists()
    # Units 1-2 are byte-identical to the untouched fixture: no tag write,
    # nothing moved, nothing parked.
    for i in (2, 3):
        rel = f"a/{i}.mp3"
        assert (env.root / rel).read_bytes() == fixture_bytes
        assert not (env.purge_dir / rel).exists()
