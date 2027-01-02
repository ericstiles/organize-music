"""Tests for the batch job handler (PLAN §6.4, catalogue P4-4).

``batch_handler`` is the ``batch`` job handler: confirm enqueues a ``batch``
job carrying the draft id (the draft batch in ``state_dir/drafts.db``), and
the handler re-checks every planned op's ``expect_row_version`` against
``library.db`` (any mismatch, or a missing ``files`` row, fails the job with
``PREVIEW_STALE`` and writes nothing), copies a fresh draft's batch and
planned ops into ``library.db`` in one transaction, consumes the draft, and
runs :func:`organize_music.ops.batch_runner.run_batch`.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from organize_music.config import Config, load_config
from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs.worker import JobContext, JobWorker
from organize_music.ops import batch_handler
from organize_music.ops.batch_handler import batch_handler as handler
from organize_music.ops.batch_runner import BatchResult
from organize_music.ops.move import plan_move_params
from organize_music.paths import path_key
from organize_music.web import drafts as web_drafts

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


def _make_draft(
    state_dir: Path,
    conn: sqlite3.Connection,
    srcs: list[str],
    dsts: list[str],
    now: str,
    kind: str = "rename",
) -> int:
    """A draft batch in ``drafts.db`` moving each ``srcs[i]`` to ``dsts[i]``
    (one planned move op per unit, unit_seq 0..n-1); returns the draft id.

    The op's ``expect_*`` tuple is captured from the ``files`` rows, the way
    a preview would.
    """
    dconn = web_drafts.open_drafts(state_dir)
    dconn.execute("BEGIN")
    try:
        cur = dconn.execute(
            "INSERT INTO batches (kind, state, description, request_json, created_at) "
            "VALUES (?, 'draft', ?, ?, ?)",
            (kind, "batch handler test", "{}", now),
        )
        batch_id = int(cur.lastrowid)
        rows = []
        for i, (src, dst) in enumerate(zip(srcs, dsts, strict=True)):
            row = conn.execute(
                "SELECT file_id, size, mtime_ns, row_version FROM files WHERE path = ?",
                (src,),
            ).fetchone()
            rows.append(
                (
                    batch_id,
                    int(row["file_id"]),
                    i,
                    src,
                    int(row["size"]),
                    int(row["mtime_ns"]),
                    int(row["row_version"]),
                    json.dumps(plan_move_params(src, dst, str(i))),
                    now,
                    now,
                )
            )
        dconn.executemany(
            "INSERT INTO operations (batch_id, file_id, unit_seq, step_seq, kind, state, "
            "expect_path, expect_size, expect_mtime_ns, expect_row_version, params_json, "
            "created_at, updated_at) "
            "VALUES (?, ?, ?, 0, 'move', 'planned', ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        dconn.commit()
    except BaseException:
        dconn.rollback()
        raise
    dconn.close()
    return batch_id


class HandlerEnv:
    """A migrated library of ``units`` audio files (``a/N.mp3`` to be moved
    to ``b/N.mp3``), a ``drafts.db`` draft batch with one planned move op per
    unit, and a queued ``batch`` job carrying the draft id over the same
    write connection to ``library.db``."""

    def __init__(self, base: Path, units: int = 5, kind: str = "rename") -> None:
        self.root = base / "lib"
        (self.root / "a").mkdir(parents=True)
        (self.root / "b").mkdir(parents=True)
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        self.state_dir = base / "state"
        self.state_dir.mkdir()
        db = self.state_dir / "library.db"
        self.conn = sqlite3.connect(db)
        self.conn.row_factory = sqlite3.Row
        # The job row's batch_id carries the drafts.db draft id, which has no
        # counterpart in library.batches yet; the real reference check happens
        # when the confirmed batch is copied in.
        self.conn.execute("PRAGMA foreign_keys=OFF")
        migrate(self.conn, db, self.state_dir / "backups", NOW)
        self.srcs: list[str] = []
        self.dsts: list[str] = []
        for i in range(units):
            src_rel, dst_rel = f"a/{i + 1}.mp3", f"b/{i + 1}.mp3"
            src = self.root / src_rel
            src.write_bytes(f"audio-content-{i + 1}".encode())
            st = src.stat()
            self.conn.execute(
                _INSERT,
                (src_rel, path_key(src_rel), src_rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
            )
            self.srcs.append(src_rel)
            self.dsts.append(dst_rel)
        self.conn.commit()
        self.repo = JobsRepo(self.conn, lambda: NOW)
        self.draft_id = _make_draft(self.state_dir, self.conn, self.srcs, self.dsts, NOW, kind)
        self.job_id = self.repo.enqueue("batch", self.draft_id)
        self.job = self.repo.get(self.job_id)
        assert self.job is not None

    def config(self, **overrides: object) -> Config:
        values: dict[str, object] = {
            "library": self.root,
            "work_dir": self.work_dir,
            "purge_dir": self.purge_dir,
            "state_dir": self.state_dir,
            "library_mount": self.root,
        }
        values.update(overrides)
        return load_config(None, overrides=values)

    def job_ctx(self) -> JobContext:
        return JobContext(self.job, self.conn, self.repo)

    def library_batch(self) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM batches").fetchone()

    def library_ops(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM operations ORDER BY unit_seq, step_seq").fetchall()

    def draft_row(self) -> sqlite3.Row | None:
        dconn = web_drafts.open_drafts(self.state_dir)
        try:
            return dconn.execute("SELECT * FROM batches").fetchone()
        finally:
            dconn.close()

    def files_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM files ORDER BY file_id").fetchall()


# --------------------------------------------------------------------------- #
# PREVIEW_STALE: rows changed since the preview -> fail, write nothing
# --------------------------------------------------------------------------- #


def test_stale_row_version_fails_with_preview_stale_and_writes_nothing(tmp_path: Path) -> None:
    env = HandlerEnv(tmp_path)
    env.conn.execute(
        "UPDATE files SET row_version = row_version + 1 WHERE path = ?", (env.srcs[2],)
    )
    env.conn.commit()
    before = env.files_rows()  # the state the handler must leave untouched
    result = handler(env.job_ctx(), env.config())
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "PREVIEW_STALE"
    assert env.library_batch() is None  # nothing was copied into library.db
    assert env.library_ops() == []
    assert env.files_rows() == before  # no files row was touched
    # The draft survives so the UI can offer to re-preview.
    assert env.draft_row() is not None


def test_missing_file_row_is_preview_stale_and_writes_nothing(tmp_path: Path) -> None:
    env = HandlerEnv(tmp_path)
    row = env.conn.execute("SELECT file_id FROM files WHERE path = ?", (env.srcs[1],)).fetchone()
    env.conn.execute("DELETE FROM files WHERE file_id = ?", (int(row["file_id"]),))
    env.conn.commit()
    result = handler(env.job_ctx(), env.config())
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "PREVIEW_STALE"
    assert env.library_batch() is None
    assert env.library_ops() == []
    assert env.draft_row() is not None


# --------------------------------------------------------------------------- #
# fresh draft: copy in one transaction, consume the draft, run the batch
# --------------------------------------------------------------------------- #


def test_fresh_draft_copies_batch_and_ops_and_calls_run_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = HandlerEnv(tmp_path)
    calls: list[tuple[int, str, int, bool, bool]] = []

    def fake_run_batch(batch_id: int, opctx: object, job: JobContext) -> BatchResult:
        # At call time the copy is already committed: batch row and all ops.
        b = opctx.conn.execute(  # type: ignore[attr-defined]
            "SELECT * FROM batches WHERE batch_id = ?", (batch_id,)
        ).fetchone()
        n_ops = opctx.conn.execute(  # type: ignore[attr-defined]
            "SELECT COUNT(*) FROM operations WHERE batch_id = ? AND state = 'planned'",
            (batch_id,),
        ).fetchone()
        calls.append(
            (batch_id, b["state"], int(n_ops[0]), opctx.conn is env.conn, opctx.root == env.root)
        )
        return BatchResult(5, 0, 0, (), None)

    monkeypatch.setattr(batch_handler, "run_batch", fake_run_batch)
    result = handler(env.job_ctx(), env.config())
    assert result.state == "succeeded"
    assert len(calls) == 1
    new_id, state, n_ops, same_conn, same_root = calls[0]
    assert state == "confirmed"  # copied 'confirmed'; run_batch moves it to running
    assert n_ops == 5  # every planned op was in the one transaction
    assert same_conn and same_root
    b = env.library_batch()
    assert b is not None and b["batch_id"] == new_id
    assert (b["kind"], b["request_json"]) == ("rename", "{}")
    got = [(op["unit_seq"], op["step_seq"], op["kind"], op["state"]) for op in env.library_ops()]
    assert got == [(i, 0, "move", "planned") for i in range(5)]
    assert env.draft_row() is None  # the draft was consumed
    assert result.result is not None and result.result["batch_id"] == new_id


def _run_via_worker(env: HandlerEnv) -> sqlite3.Connection:
    """Claim and run the queued batch job through the real worker (the
    registration path), and return a fresh connection for assertions.

    The env's connection is closed first: the worker owns the only write
    connection (PLAN §6.4 "One writer"), exactly as in ``serve``.
    """
    env.conn.close()
    worker = JobWorker(
        env.state_dir / "library.db",
        handlers={"batch": lambda ctx: handler(ctx, env.config())},
        clock=lambda: NOW,
    )
    try:
        worker.run_once()
    finally:
        worker.stop()
    conn = sqlite3.connect(env.state_dir / "library.db")
    conn.row_factory = sqlite3.Row
    return conn


def test_fresh_draft_runs_batch_end_to_end(tmp_path: Path) -> None:
    env = HandlerEnv(tmp_path)
    conn = _run_via_worker(env)
    b = conn.execute("SELECT * FROM batches").fetchone()
    assert b is not None
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        5,
        5,
        0,
        0,
    )
    ops = conn.execute(
        "SELECT state FROM operations WHERE batch_id = ? ORDER BY unit_seq", (b["batch_id"],)
    ).fetchall()
    assert [op["state"] for op in ops] == ["committed"] * 5
    for i in range(5):
        assert (env.root / env.dsts[i]).read_bytes() == f"audio-content-{i + 1}".encode()
        assert not (env.root / env.srcs[i]).exists()
    assert env.draft_row() is None
    job = JobsRepo(conn, lambda: NOW).get(env.job_id)
    assert job is not None and job.state == "succeeded"
    assert job.result is not None
    assert job.result["batch_id"] == b["batch_id"]
    assert job.result["state"] == "completed"
    assert job.result["stopped_by"] is None
    assert (job.progress_done, job.progress_total) == (5, 5)


def test_cancelled_batch_cancels_the_job(tmp_path: Path) -> None:
    env = HandlerEnv(tmp_path)
    env.repo.request_cancel(env.job_id)
    conn = _run_via_worker(env)
    b = conn.execute("SELECT * FROM batches").fetchone()
    assert b is not None and b["state"] == "cancelled"
    ops = conn.execute(
        "SELECT state FROM operations WHERE batch_id = ? ORDER BY unit_seq", (b["batch_id"],)
    ).fetchall()
    assert [op["state"] for op in ops] == ["skipped"] * 5
    assert env.draft_row() is None
    job = JobsRepo(conn, lambda: NOW).get(env.job_id)
    assert job is not None and job.state == "cancelled"


# --------------------------------------------------------------------------- #
# reservation row adoption (organize_music-7wr)
# --------------------------------------------------------------------------- #


def test_copy_batch_adopts_reserved_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A library ``batches`` row with the draft's id (the confirm's
    reservation, state ``'discarded'``) is adopted: after the handler runs
    there is exactly one ``batches`` row with that id, its state has moved
    on from ``'discarded'``, and the operations carry that id."""
    env = HandlerEnv(tmp_path)
    env.conn.execute(
        "INSERT INTO batches (batch_id, kind, state, description, request_json, "
        "created_at) VALUES (?, 'rename', 'discarded', 'rename by pattern', '{}', ?)",
        (env.draft_id, NOW),
    )
    env.conn.commit()
    calls: list[int] = []

    def fake_run_batch(batch_id: int, opctx: object, job: JobContext) -> BatchResult:
        calls.append(batch_id)
        return BatchResult(5, 0, 0, (), None)

    monkeypatch.setattr(batch_handler, "run_batch", fake_run_batch)
    result = handler(env.job_ctx(), env.config())
    assert result.state == "succeeded"
    assert calls == [env.draft_id]  # the runner got the reservation id
    rows = env.conn.execute("SELECT * FROM batches WHERE batch_id = ?", (env.draft_id,)).fetchall()
    assert len(rows) == 1  # no second row was inserted
    assert rows[0]["state"] == "confirmed"  # moved on from 'discarded'
    assert [op["batch_id"] for op in env.library_ops()] == [env.draft_id] * 5
    assert result.result is not None and result.result["batch_id"] == env.draft_id


def test_copy_batch_inserts_when_no_reserved_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No pre-existing row with the draft's id: the copy inserts a new
    ``'confirmed'`` batch row (the behaviour of a batch job created by
    another path, unchanged)."""
    env = HandlerEnv(tmp_path)
    calls: list[int] = []

    def fake_run_batch(batch_id: int, opctx: object, job: JobContext) -> BatchResult:
        calls.append(batch_id)
        return BatchResult(5, 0, 0, (), None)

    monkeypatch.setattr(batch_handler, "run_batch", fake_run_batch)
    result = handler(env.job_ctx(), env.config())
    assert result.state == "succeeded"
    b = env.library_batch()
    assert b is not None
    assert (b["kind"], b["state"]) == ("rename", "confirmed")
    assert [op["batch_id"] for op in env.library_ops()] == [b["batch_id"]] * 5
    assert calls == [b["batch_id"]]
    assert result.result is not None and result.result["batch_id"] == b["batch_id"]


def test_copy_refuses_a_reserved_row_already_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row with the draft's id already ``'confirmed'`` (a retried job) is
    not re-adopted: the copy fails with a clear message, the row is
    untouched, no operations are written, and the batch never runs."""
    env = HandlerEnv(tmp_path)
    env.conn.execute(
        "INSERT INTO batches (batch_id, kind, state, description, request_json, "
        "created_at, confirmed_at) "
        "VALUES (?, 'rename', 'confirmed', 'rename by pattern', '{}', ?, ?)",
        (env.draft_id, NOW, NOW),
    )
    env.conn.commit()
    calls: list[int] = []

    def fake_run_batch(batch_id: int, opctx: object, job: JobContext) -> BatchResult:
        calls.append(batch_id)
        return BatchResult(0, 0, 0, (), None)

    monkeypatch.setattr(batch_handler, "run_batch", fake_run_batch)
    result = handler(env.job_ctx(), env.config())
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "INTERNAL"
    assert "confirmed" in result.error[1]  # the message names the state
    assert calls == []  # the batch never ran
    rows = env.conn.execute("SELECT * FROM batches WHERE batch_id = ?", (env.draft_id,)).fetchall()
    assert len(rows) == 1 and rows[0]["state"] == "confirmed"  # untouched
    assert env.library_ops() == []  # no half-copied operations
    assert env.draft_row() is None  # consumed before the copy, as on any crash


# --------------------------------------------------------------------------- #
# guards: missing draft, missing draft id, unmounted library
# --------------------------------------------------------------------------- #


def test_missing_draft_fails_internal_and_writes_nothing(tmp_path: Path) -> None:
    env = HandlerEnv(tmp_path)
    env.job_id = env.repo.enqueue("batch", 9999)
    env.job = env.repo.get(env.job_id)
    result = handler(env.job_ctx(), env.config())
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "INTERNAL"
    assert env.library_batch() is None
    assert env.library_ops() == []


def test_batch_job_without_draft_id_fails_internal(tmp_path: Path) -> None:
    env = HandlerEnv(tmp_path)
    env.job_id = env.repo.enqueue("batch")  # batch_id NULL
    env.job = env.repo.get(env.job_id)
    result = handler(env.job_ctx(), env.config())
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "INTERNAL"
    assert env.library_batch() is None
    assert env.draft_row() is not None  # never even loaded


def test_unmounted_library_refuses_with_library_not_mounted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = HandlerEnv(tmp_path)
    monkeypatch.setattr("os.path.ismount", lambda path: False)
    result = handler(env.job_ctx(), env.config(library_mount_is_mount_point=True))
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "LIBRARY_NOT_MOUNTED"
    assert env.library_batch() is None
    assert env.library_ops() == []
    assert env.draft_row() is not None  # not consumed


def test_quarantine_batch_without_quarantine_dir_fails_job(tmp_path: Path) -> None:
    """A quarantine draft without a configured quarantine directory fails the
    whole job with INTERNAL before the draft is consumed (plan C4).

    Host-independent by construction: ``quarantine`` is forced to ``None`` on
    the built config -- ``load_config`` skips ``None`` overrides, so a host's
    ``MUSIC_QUARANTINE``, config file or library-defaulted quarantine must not
    supply one.
    """
    env = HandlerEnv(tmp_path, kind="quarantine")
    config = dataclasses.replace(env.config(), quarantine=None)
    result = handler(env.job_ctx(), config)
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "INTERNAL"
    assert env.library_batch() is None  # nothing was copied into library.db
    assert env.library_ops() == []
    # The draft survives so the UI can offer to re-preview.
    assert env.draft_row() is not None


@pytest.mark.parametrize("mount_declared", [False, True], ids=["mount-check-off", "mount-check-on"])
def test_no_library_configured_fails_internal(
    tmp_path: Path,
    mount_declared: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing library fails INTERNAL regardless of the mount gate.

    Host-independent by construction: the mount flag is set explicitly so
    the host's config cannot leak in, and ``library`` is forced to ``None``
    on the built config -- ``load_config`` skips ``None`` overrides, so a
    host's ``MUSIC_LIB`` or config file must not supply a library. With the
    mount check off the gate is skipped; with it on the tmp library is
    declared mounted (``os.path.ismount`` patched), so the gate is satisfied
    and the library check is what actually fires.
    """
    env = HandlerEnv(tmp_path)
    monkeypatch.setattr("os.path.ismount", lambda path: mount_declared)
    config = dataclasses.replace(
        env.config(library_mount_is_mount_point=mount_declared), library=None
    )
    result = handler(env.job_ctx(), config)
    assert result.state == "failed"
    assert result.error is not None
    assert result.error[0] == "INTERNAL"
    assert env.library_batch() is None
    assert env.draft_row() is not None
