"""Tests for the batch runner (PLAN §6.4, catalogue P4-4).

``run_batch`` executes a confirmed batch's planned operations unit by unit
through :func:`organize_music.ops.move.run_move`, applying the plan's stop and
cancel rules:

* a per-unit error (``COLLISION``, ``PRECONDITION_FAILED``, ...) records the
  unit failed and the batch continues;
* a :data:`organize_music.errors.STOPS_BATCH` code -- or three consecutive
  ``PERMISSION`` errors -- skips the remaining planned ops and stops the
  batch (``stopped``);
* a cancel requested between units skips the remaining planned ops and
  cancels the batch (``cancelled``).

Every unit here is an audio unit with a single move step (art units and
retag steps arrive in organize_music-dnl.10.3 and P5-6).
"""

from __future__ import annotations

import errno
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.fsops.primitives import DestinationExists, UnsupportedPlatform
from organize_music.fsops.protocol import RealFs
from organize_music.jobs.worker import JobContext
from organize_music.ops import step_dispatch
from organize_music.ops.batch_runner import BatchResult, run_batch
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


class BatchEnv:
    """A library of ``units`` files in ``a/`` plus a confirmed batch moving
    each to ``b/<n>.mp3`` (one planned move op per unit, unit_seq 0..n-1),
    and a queued ``batch`` job over the same write connection."""

    def __init__(self, base: Path, units: int = 5) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        db_dir = self.work_dir / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        self.conn = _open_migrated(db_dir)
        (self.root / "a").mkdir(parents=True)
        (self.root / "b").mkdir(parents=True)
        self.srcs: list[str] = []
        self.dsts: list[str] = []
        for i in range(units):
            src_rel, dst_rel = f"a/{i + 1}.mp3", f"b/{i + 1}.mp3"
            content = f"audio-content-{i + 1}".encode()
            src = self.root / src_rel
            src.write_bytes(content)
            st = src.stat()
            self.conn.execute(
                _INSERT,
                (src_rel, path_key(src_rel), src_rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
            )
            self.conn.commit()
            self.srcs.append(src_rel)
            self.dsts.append(dst_rel)
        oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        self.batch_id = oplog.create_batch("rename", "batch runner test", "{}")
        self.op_ids: list[int] = []
        for i in range(units):
            src, dst = self.srcs[i], self.dsts[i]
            row = self.conn.execute(
                "SELECT size, mtime_ns, row_version FROM files WHERE path = ?", (src,)
            ).fetchone()
            self.op_ids.append(
                oplog.add_op(
                    self.batch_id,
                    fid_for(self.conn, src),
                    unit_seq=i,
                    step_seq=0,
                    kind="move",
                    expect=(src, int(row["size"]), int(row["mtime_ns"]), int(row["row_version"])),
                    params=plan_move_params(src, dst, str(i)),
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


def fid_for(conn: sqlite3.Connection, rel: str) -> int:
    return int(conn.execute("SELECT file_id FROM files WHERE path = ?", (rel,)).fetchone()[0])


# --------------------------------------------------------------------------- #
# fault-injecting filesystem wrappers
# --------------------------------------------------------------------------- #


class _FailingFs(RealFs):
    """A RealFs that raises ``OSError(errno_no)`` when a call touches a
    denied path (the path itself or a path under a denied directory)."""

    def __init__(self, errno_no: int, deny: frozenset[Path]) -> None:
        self._errno = errno_no
        self._deny = deny

    def _guard(self, *paths: Path) -> None:
        for p in paths:
            if any(p == d or d in p.parents for d in self._deny):
                raise OSError(self._errno, f"fault injected at {p}")

    def rename_noreplace(self, src: Path, dst: Path) -> None:
        self._guard(src, dst)
        super().rename_noreplace(src, dst)

    def fsync_file(self, path: Path) -> None:
        self._guard(path)
        super().fsync_file(path)

    def fsync_dir(self, path: Path) -> None:
        self._guard(path)
        super().fsync_dir(path)

    def mkdir_one(self, path: Path) -> None:
        self._guard(path)
        super().mkdir_one(path)

    def rmdir_if_empty(self, path: Path) -> bool:
        self._guard(path)
        return super().rmdir_if_empty(path)

    def copy_new(self, src: Path, dst: Path) -> None:
        self._guard(src, dst)
        super().copy_new(src, dst)

    def discard_temp(self, work_dir: Path, path: Path) -> None:
        self._guard(path)
        super().discard_temp(work_dir, path)

    def entry_exists(self, parent: Path, name: str) -> bool:
        self._guard(parent / name)
        return super().entry_exists(parent, name)

    def same_device(self, *paths: Path) -> bool:
        self._guard(*paths)
        return super().same_device(*paths)


class _EioRenameFs(RealFs):
    """A RealFs whose ``rename_noreplace`` raises ``OSError(EIO)`` for one
    source path (FaultyFs raising OSError(EIO), plan §11 style)."""

    def __init__(self, fail_src: Path) -> None:
        self._fail_src = fail_src

    def rename_noreplace(self, src: Path, dst: Path) -> None:
        if src == self._fail_src:
            raise OSError(errno.EIO, "simulated disk error")
        super().rename_noreplace(src, dst)


class _DestExistsRenameFs(RealFs):
    """A RealFs whose ``rename_noreplace`` raises ``DestinationExists`` for
    one source (a TOCTOU race: the name was free when checked, taken by the
    time of the rename)."""

    def __init__(self, fail_src: Path) -> None:
        self._fail_src = fail_src

    def rename_noreplace(self, src: Path, dst: Path) -> None:
        if src == self._fail_src:
            raise DestinationExists(f"destination already exists: {dst}")
        super().rename_noreplace(src, dst)


class _UnsupportedRenameFs(RealFs):
    """A RealFs whose ``rename_noreplace`` raises ``UnsupportedPlatform``
    for one source (the platform lacks the no-replace rename)."""

    def __init__(self, fail_src: Path) -> None:
        self._fail_src = fail_src

    def rename_noreplace(self, src: Path, dst: Path) -> None:
        if src == self._fail_src:
            raise UnsupportedPlatform("no-replace rename unavailable")
        super().rename_noreplace(src, dst)


class _CancelAfterFs(RealFs):
    """A RealFs that runs ``request_cancel`` after a number of fs calls.

    A plain move into an existing folder makes six fs calls (entry_exists,
    same_device, rename, two fsync_dir, and the best-effort rmdir of the
    emptied source folder), so ``after_calls=6`` cancels right after the
    first unit's last fs call -- before the second unit is touched.
    """

    def __init__(self, after_calls: int, request_cancel: Callable[[], None]) -> None:
        self._after = after_calls
        self._request_cancel = request_cancel
        self.calls = 0

    def _tick(self) -> None:
        self.calls += 1
        if self.calls == self._after:
            self._request_cancel()

    def rename_noreplace(self, src: Path, dst: Path) -> None:
        self._tick()
        return super().rename_noreplace(src, dst)

    def fsync_file(self, path: Path) -> None:
        self._tick()
        super().fsync_file(path)

    def fsync_dir(self, path: Path) -> None:
        self._tick()
        super().fsync_dir(path)

    def mkdir_one(self, path: Path) -> None:
        self._tick()
        super().mkdir_one(path)

    def rmdir_if_empty(self, path: Path) -> bool:
        self._tick()
        return super().rmdir_if_empty(path)

    def copy_new(self, src: Path, dst: Path) -> None:
        self._tick()
        super().copy_new(src, dst)

    def discard_temp(self, work_dir: Path, path: Path) -> None:
        self._tick()
        super().discard_temp(work_dir, path)

    def entry_exists(self, parent: Path, name: str) -> bool:
        self._tick()
        return super().entry_exists(parent, name)

    def same_device(self, *paths: Path) -> bool:
        self._tick()
        return super().same_device(*paths)


# --------------------------------------------------------------------------- #
# happy path
# --------------------------------------------------------------------------- #


def test_all_units_commit_completes_the_batch(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=5, failed=0, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        5,
        5,
        0,
        0,
    )
    assert b["finished_at"] == NOW
    assert [op["state"] for op in env.ops()] == ["committed"] * 5
    for i in range(5):
        assert env.holds(env.dsts[i], f"audio-content-{i + 1}".encode())
        assert not (env.root / env.srcs[i]).exists()
    job = env.repo.get(env.job_id)
    assert job is not None and (job.progress_done, job.progress_total) == (5, 5)


# --------------------------------------------------------------------------- #
# per-unit errors: recorded, batch continues (PLAN §6.4 "Per-file, resumable")
# --------------------------------------------------------------------------- #


def test_one_collision_gives_completed_with_errors_and_4_committed(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    (env.root / env.dsts[2]).write_bytes(b"someone-elses-bytes")
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=4, failed=1, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        5,
        4,
        1,
        0,
    )
    ops = env.ops()
    assert ops[2]["state"] == "failed"
    assert ops[2]["error_code"] == "COLLISION"
    assert env.holds(env.srcs[2], b"audio-content-3")  # the source was untouched
    assert env.holds(env.dsts[2], b"someone-elses-bytes")  # nothing was replaced
    for i in (0, 1, 3, 4):
        assert ops[i]["state"] == "committed"
        assert env.holds(env.dsts[i], f"audio-content-{i + 1}".encode())


def test_precondition_failure_records_the_unit_and_continues(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    # The disk file changed after the op's precondition was captured. The
    # precheck (mau.16) catches it before the unit's first step: the op is
    # skipped (not failed by the step's own recheck), the row is untouched,
    # the unit counts failed, and the batch continues.
    (env.root / env.srcs[1]).write_bytes(b"tampered-and-longer-bytes")
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=4, failed=1, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        5,
        4,
        1,
        0,
    )
    ops = env.ops()
    assert ops[1]["state"] == "skipped"
    assert ops[1]["error_code"] is None
    # The row is untouched: the precheck writes nothing (no flip to 'changed').
    row = env.conn.execute(
        "SELECT status, row_version FROM files WHERE path = ?", (env.srcs[1],)
    ).fetchone()
    assert (row["status"], int(row["row_version"])) == ("present", 1)


# --------------------------------------------------------------------------- #
# STOPS_BATCH codes: remaining ops skipped, batch stopped (PLAN §6.4)
# --------------------------------------------------------------------------- #


def test_io_error_on_unit_two_stops_the_batch(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    fs = _EioRenameFs(env.root / env.srcs[1])
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    assert result == BatchResult(
        succeeded=1, failed=1, skipped=3, partial=(), stopped_by="IO_ERROR"
    )
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "stopped",
        5,
        1,
        1,
        3,
    )
    assert b["finished_at"] == NOW
    ops = env.ops()
    assert ops[0]["state"] == "committed"
    # Unit 2's rename failed mid-intent: the op is left active for startup
    # recovery and its file is untouched at the source.
    assert ops[1]["state"] == "intent"
    assert env.holds(env.srcs[1], b"audio-content-2")
    # Units 3-5 were skipped and nothing was touched for them.
    for i in (2, 3, 4):
        assert ops[i]["state"] == "skipped"
        assert env.holds(env.srcs[i], f"audio-content-{i + 1}".encode())
        assert not (env.root / env.dsts[i]).exists()
    job = env.repo.get(env.job_id)
    assert job is not None and (job.progress_done, job.progress_total) == (2, 5)


@pytest.mark.parametrize("errno_no, code", [(errno.ENOSPC, "OUT_OF_SPACE")])
def test_other_stops_batch_codes_stop_too(tmp_path: Path, errno_no: int, code: str) -> None:
    env = BatchEnv(tmp_path)
    fs = _FailingFs(errno_no, frozenset({env.root / env.dsts[1]}))
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    assert result == BatchResult(succeeded=1, failed=1, skipped=3, partial=(), stopped_by=code)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "stopped",
        5,
        1,
        1,
        3,
    )
    ops = env.ops()
    assert [op["state"] for op in ops[2:]] == ["skipped"] * 3
    # The failure happened in the planned stage, so unit 2's op is still
    # planned (re-runnable) and its file is untouched.
    assert ops[1]["state"] == "planned"
    assert env.holds(env.srcs[1], b"audio-content-2")


# --------------------------------------------------------------------------- #
# cancel: takes effect between units (PLAN §6.4)
# --------------------------------------------------------------------------- #


def test_cancel_after_unit_one_cancels_the_batch(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    seen_states: list[str] = []

    def request_cancel() -> None:
        seen_states.append(env.batch()["state"])
        env.repo.request_cancel(env.job_id)

    fs = _CancelAfterFs(6, request_cancel)
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    assert result == BatchResult(succeeded=1, failed=0, skipped=4, partial=(), stopped_by=None)
    # While unit 1 ran, the batch was in the 'running' state.
    assert seen_states == ["running"]
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "cancelled",
        5,
        1,
        0,
        4,
    )
    ops = env.ops()
    assert ops[0]["state"] == "committed"
    for i in (1, 2, 3, 4):
        assert ops[i]["state"] == "skipped"
        assert env.holds(env.srcs[i], f"audio-content-{i + 1}".encode())
        assert not (env.root / env.dsts[i]).exists()
    job = env.repo.get(env.job_id)
    assert job is not None and (job.progress_done, job.progress_total) == (1, 5)


# --------------------------------------------------------------------------- #
# three consecutive PERMISSION errors stop the batch (PLAN §6.4)
# --------------------------------------------------------------------------- #


def test_three_consecutive_permission_errors_stop_the_batch(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    deny = frozenset({env.root / env.dsts[i] for i in range(3)})
    fs = _FailingFs(errno.EACCES, deny)
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    assert result == BatchResult(
        succeeded=0, failed=3, skipped=2, partial=(), stopped_by="PERMISSION"
    )
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "stopped",
        5,
        0,
        3,
        2,
    )
    ops = env.ops()
    for i in range(3):
        assert ops[i]["state"] == "planned"  # failed in the planned stage
        assert ops[i]["error_code"] is None  # the row never recorded a step error
        assert env.holds(env.srcs[i], f"audio-content-{i + 1}".encode())
    for i in (3, 4):
        assert ops[i]["state"] == "skipped"
        assert env.holds(env.srcs[i], f"audio-content-{i + 1}".encode())


def test_permission_streak_resets_on_a_success(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    # Units 1, 3 and 4 hit EACCES, but unit 2 and unit 5 succeed between them,
    # so the streak never reaches three and the batch runs to completion.
    deny = frozenset({env.root / env.dsts[i] for i in (0, 2, 3)})
    fs = _FailingFs(errno.EACCES, deny)
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    assert result == BatchResult(succeeded=2, failed=3, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        5,
        2,
        3,
        0,
    )
    ops = env.ops()
    for i in (0, 2, 3):
        assert ops[i]["state"] == "planned"
    for i in (1, 4):
        assert ops[i]["state"] == "committed"
        assert env.holds(env.dsts[i], f"audio-content-{i + 1}".encode())


# --------------------------------------------------------------------------- #
# edge cases and guards
# --------------------------------------------------------------------------- #


def test_destination_exists_is_recorded_as_collision_and_continues(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    fs = _DestExistsRenameFs(env.root / env.srcs[0])
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    # COLLISION is a per-unit error: the batch continues with the rest.
    assert result == BatchResult(succeeded=4, failed=1, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        5,
        4,
        1,
        0,
    )
    ops = env.ops()
    assert ops[0]["state"] == "intent"  # left active for startup recovery
    assert env.holds(env.srcs[0], b"audio-content-1")
    for i in range(1, 5):
        assert ops[i]["state"] == "committed"


def test_unsupported_platform_failure_stops_the_batch(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    fs = _UnsupportedRenameFs(env.root / env.srcs[0])
    result = run_batch(env.batch_id, env.ctx(fs), env.job_ctx())
    # UNSUPPORTED_PLATFORM is in STOPS_BATCH: the batch stops, rest skipped.
    assert result == BatchResult(
        succeeded=0, failed=1, skipped=4, partial=(), stopped_by="UNSUPPORTED_PLATFORM"
    )
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "stopped",
        5,
        0,
        1,
        4,
    )
    ops = env.ops()
    assert ops[0]["state"] == "intent"
    assert [op["state"] for op in ops[1:]] == ["skipped"] * 4
    for i in range(5):
        assert env.holds(env.srcs[i], f"audio-content-{i + 1}".encode())
        assert not (env.root / env.dsts[i]).exists()


def test_exception_after_a_terminal_op_counts_the_ops_own_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BatchEnv(tmp_path)
    real_run_move = step_dispatch.run_move

    def flaky_run_move(op: Operation, ctx: OpContext) -> Operation:
        if op.unit_seq == 1:
            # The change lands between the unit's precheck and the step's own
            # recheck: the move commits 'failed'/PRECONDITION_FAILED.
            (ctx.root / op.expect_path).write_bytes(b"tampered-and-longer-bytes")
        out = real_run_move(op, ctx)
        if op.unit_seq == 1:
            raise OSError(errno.EIO, "raised after the op committed")
        return out

    monkeypatch.setattr(step_dispatch, "run_move", flaky_run_move)
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    # The op committed 'failed'/PRECONDITION_FAILED before the raise, so the
    # runner counts the op's own terminal state, not the mapped OSError.
    assert result == BatchResult(succeeded=4, failed=1, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        5,
        4,
        1,
        0,
    )
    ops = env.ops()
    assert ops[1]["state"] == "failed"
    assert ops[1]["error_code"] == "PRECONDITION_FAILED"


def test_run_batch_on_an_unknown_batch_raises_lookup_error(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    with pytest.raises(LookupError):
        run_batch(9999, env.ctx(RealFs()), env.job_ctx())


def test_run_batch_on_an_already_settled_batch_is_a_noop(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    again = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert again == BatchResult(succeeded=0, failed=0, skipped=0, partial=(), stopped_by=None)
    # The settled counters are preserved: the no-op must not zero them.
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        5,
        5,
        0,
        0,
    )


def test_partial_unit_when_a_committed_step_is_followed_by_a_failed_one(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    oplog = OplogRepo(env.conn, mirror=lambda r: None, clock=lambda: NOW)
    # Unit 1 (unit_seq=1) gets two move steps: step 0 commits (a/2.mp3 ->
    # b/2.mp3) and step 1 then fails, its precondition no longer holding
    # (the shape of a future retag-then-move unit: retag committed, move I/O
    # error). The unit is partial: shown with a retry action (PLAN §6.4).
    row = env.conn.execute(
        "SELECT size, mtime_ns, row_version FROM files WHERE path = ?", (env.srcs[1],)
    ).fetchone()
    env.conn.execute("DELETE FROM operations WHERE op_id = ?", (env.op_ids[1],))
    env.conn.commit()
    fid = fid_for(env.conn, env.srcs[1])
    expect = (env.srcs[1], int(row["size"]), int(row["mtime_ns"]), int(row["row_version"]))
    env.op_ids[1] = oplog.add_op(
        env.batch_id,
        fid,
        unit_seq=1,
        step_seq=0,
        kind="move",
        expect=expect,
        params=plan_move_params(env.srcs[1], env.dsts[1], "1a"),
    )
    oplog.add_op(
        env.batch_id,
        fid,
        unit_seq=1,
        step_seq=1,
        kind="move",
        expect=expect,
        params=plan_move_params(env.srcs[1], "b/2-dup.mp3", "1b"),
    )
    env.conn.commit()
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=4, failed=1, skipped=0, partial=(1,), stopped_by=None)
    b = env.batch()
    # The partial unit counts in the batch's failed column; the state is
    # completed_with_errors.
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed_with_errors",
        5,
        4,
        1,
        0,
    )
    assert env.holds(env.dsts[1], b"audio-content-2")  # step 0's move happened
    assert not (env.root / "b/2-dup.mp3").exists()  # step 1 moved nothing


def test_empty_batch_completes_without_ops(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)
    for op_id in env.op_ids:
        env.conn.execute("DELETE FROM operations WHERE op_id = ?", (op_id,))
    env.conn.commit()
    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())
    assert result == BatchResult(succeeded=0, failed=0, skipped=0, partial=(), stopped_by=None)
    b = env.batch()
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        0,
        0,
        0,
        0,
    )


# --------------------------------------------------------------------------- #
# emptied-folder reporting in the result (PLAN §6.6, P4-5)
# --------------------------------------------------------------------------- #


def test_batch_result_lists_a_folder_kept_for_info_files(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path, units=3)
    (env.root / "a/info.nfo").write_text("release notes", encoding="utf-8")

    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())

    assert result.succeeded == 3
    assert (env.root / "a/info.nfo").is_file()  # the folder stayed
    # All three units emptied 'a', but the kept folder is listed once.
    assert result.messages == ("kept folder a: holds only .nfo, .txt, .m3u",)


def test_batch_result_has_no_messages_when_folders_empty_out(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path)

    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())

    assert result.succeeded == 5
    assert result.messages == ()
    assert not (env.root / "a").exists()  # fully emptied: removed, nothing to list


def test_batch_result_does_not_list_a_folder_holding_real_files(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path, units=3)
    (env.root / "a/kept.mp3").write_bytes(b"stays behind")

    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())

    assert result.succeeded == 3
    assert (env.root / "a/kept.mp3").is_file()
    assert result.messages == ()  # a folder with real content is not listed


def test_batch_result_does_not_list_a_mixed_folder(tmp_path: Path) -> None:
    env = BatchEnv(tmp_path, units=3)
    (env.root / "a/info.nfo").write_text("x", encoding="utf-8")
    (env.root / "a/kept.mp3").write_bytes(b"stays behind")

    result = run_batch(env.batch_id, env.ctx(RealFs()), env.job_ctx())

    assert result.succeeded == 3
    assert result.messages == ()  # only a folder holding ONLY info files is listed
