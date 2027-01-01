"""Tests for the batch handler on edit drafts (organize_music-mau.17).

The handler copies a confirmed draft into ``library.db`` and runs it.  An
edit draft (kind ``'edit'``: a retag with an optional move, PLAN §6.4 units)
must be copied and run to completion.  The unit's steps capture different
preconditions: the retag step's ``expect_*`` is the pre-edit row snapshot,
but the move step's is the POST-retag state (the tagged size and mtime and
the version bumped by the retag's commit) -- a later step's ``expect_*``
describes the state the earlier steps of the same unit produce (``ops/
unit_precheck.py``), so it is the unit's first step that signals preview
staleness, not every op.  The kind itself is checked at the schema, not in
the handler: both the draft and library ``batches`` tables ``CHECK`` the
kind (``'edit'`` admitted), so an unknown kind never reaches the handler.

The retag swaps a re-tagged copy in at the library path, so the move step's
precondition is the post-retag state; the mtime is not predictable (the tag
write re-saves the copy), so these tests pin it (as
``tests/ops/test_batch_runner_edit.py`` does) and precompute the tagged
bytes and size (a mediafile save is deterministic for identical input
bytes).  The free-space precondition is stubbed (the reserve arithmetic is
covered by ``tests/fsops``).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

import organize_music.ops.retag as retag_mod
import organize_music.ops.unit_precheck as unit_precheck_mod
from organize_music.audiohash import audio_hash
from organize_music.config import Config, load_config
from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs.worker import JobContext, JobWorker
from organize_music.ops.batch_handler import batch_handler as handler
from organize_music.ops.move import plan_move_params
from organize_music.ops.retag import plan_retag_params
from organize_music.paths import path_key
from organize_music.tags.writer import read_fields, write_fields
from organize_music.web import drafts as web_drafts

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


class EditHandlerEnv:
    """A library of two ``a/<n>.mp3`` files (copies of the silence fixture),
    a kind ``'edit'`` draft batch in ``drafts.db`` (per unit a planned retag
    step -- set ``artist`` to ``New Artist <n+1>`` -- followed by a planned
    move step to ``b/<n+1>.mp3``), and a queued ``batch`` job carrying the
    draft id over the same write connection to ``library.db``.

    The retag step captures the pre-edit precondition (the row's size,
    mtime and version); the move step captures the post-retag state (the
    precomputed tagged size, the pinned mtime, version + 1).
    """

    def __init__(self, base: Path) -> None:
        self.root = base / "lib"
        (self.root / "a").mkdir(parents=True)
        (self.root / "b").mkdir(parents=True)
        self.work_dir = base / "work"
        (self.work_dir / "tmp").mkdir(parents=True)
        self.purge_dir = base / "purge"
        self.purge_dir.mkdir(parents=True)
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
        self.afters: list[dict[str, object]] = []
        self.originals: list[bytes] = []
        self.tagged: list[bytes] = []
        self.tagged_sizes: list[int] = []
        self.audio_hashes: list[str] = []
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
            self.audio_hashes.append(audio_hash(src, "mp3")[0])
            self.conn.execute(
                "UPDATE files SET audio_hash = ?, hash_kind = 'audio', "
                "hash_size = ?, hash_mtime_ns = ? WHERE path = ?",
                (self.audio_hashes[i], st.st_size, st.st_mtime_ns, rel),
            )
            self.conn.commit()
            data, size = _tagged_probe(src, "mp3", {"artist": f"New Artist {i + 1}"})
            self.srcs.append(rel)
            self.dsts.append(f"b/{i + 1}.mp3")
            self.afters.append({"artist": f"New Artist {i + 1}"})
            self.originals.append(src.read_bytes())
            self.tagged.append(data)
            self.tagged_sizes.append(size)
        self.repo = JobsRepo(self.conn, lambda: NOW)
        self.draft_id = self._make_draft()
        self.job_id = self.repo.enqueue("batch", self.draft_id)
        self.job = self.repo.get(self.job_id)
        assert self.job is not None

    def _make_draft(self) -> int:
        """The kind ``'edit'`` draft batch in ``drafts.db``; returns its id.

        Explicit op ids: the retag params' ``tmp`` name carries the op id, so
        the two units' temp names differ.  The op's ``expect_*`` tuples are
        captured the way a preview would (per step, not per unit).
        """
        dconn = web_drafts.open_drafts(self.state_dir)
        dconn.execute("BEGIN")
        try:
            cur = dconn.execute(
                "INSERT INTO batches (kind, state, description, request_json, created_at) "
                "VALUES ('edit', 'draft', ?, ?, ?)",
                ("edit draft test", "{}", NOW),
            )
            batch_id = int(cur.lastrowid)
            rows = []
            for i in range(2):
                row = self.conn.execute(
                    "SELECT file_id, size, mtime_ns, row_version FROM files WHERE path = ?",
                    (self.srcs[i],),
                ).fetchone()
                version = int(row["row_version"])
                rows.append(
                    (
                        101 + i * 2,
                        batch_id,
                        int(row["file_id"]),
                        i,
                        0,
                        "retag",
                        self.srcs[i],
                        int(row["size"]),
                        int(row["mtime_ns"]),
                        version,
                        json.dumps(
                            plan_retag_params(
                                op_id=101 + i * 2,
                                path=self.srcs[i],
                                before={},
                                after=self.afters[i],
                                expect_audio_hash=self.audio_hashes[i],
                                parked=self.srcs[i],
                            )
                        ),
                        NOW,
                        NOW,
                    )
                )
                rows.append(
                    (
                        102 + i * 2,
                        batch_id,
                        int(row["file_id"]),
                        i,
                        1,
                        "move",
                        self.srcs[i],
                        self.tagged_sizes[i],
                        PIN_NS,
                        version + 1,
                        json.dumps(plan_move_params(self.srcs[i], self.dsts[i], f"m{i}")),
                        NOW,
                        NOW,
                    )
                )
            dconn.executemany(
                "INSERT INTO operations (op_id, batch_id, file_id, unit_seq, step_seq, kind, "
                "state, expect_path, expect_size, expect_mtime_ns, expect_row_version, "
                "params_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            dconn.commit()
        except BaseException:
            dconn.rollback()
            raise
        dconn.close()
        return batch_id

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

    def draft_row(self) -> sqlite3.Row | None:
        dconn = web_drafts.open_drafts(self.state_dir)
        try:
            return dconn.execute("SELECT * FROM batches").fetchone()
        finally:
            dconn.close()


def _run_via_worker(env: EditHandlerEnv) -> sqlite3.Connection:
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


def test_edit_draft_is_copied_and_run_to_completion(tmp_path: Path, pinned: None) -> None:
    """A kind ``'edit'`` draft is copied into ``library.db`` and runs to
    completion: both units commit retag then move, the originals park in the
    purge folder, the rows follow the files, the draft is consumed, and the
    job succeeds."""
    env = EditHandlerEnv(tmp_path)
    conn = _run_via_worker(env)
    b = conn.execute("SELECT * FROM batches").fetchone()
    assert b is not None
    assert b["kind"] == "edit"
    assert (b["state"], b["total"], b["succeeded"], b["failed"], b["skipped"]) == (
        "completed",
        2,
        2,
        0,
        0,
    )
    ops = conn.execute(
        "SELECT unit_seq, step_seq, kind, state FROM operations WHERE batch_id = ? "
        "ORDER BY unit_seq, step_seq",
        (b["batch_id"],),
    ).fetchall()
    assert [(op["kind"], op["state"]) for op in ops] == [
        ("retag", "committed"),
        ("move", "committed"),
    ] * 2
    for i in range(2):
        src, dst = env.srcs[i], env.dsts[i]
        # The re-tagged copy was swapped in and then moved to the new path.
        assert (env.root / dst).read_bytes() == env.tagged[i]
        assert read_fields(env.root / dst)["artist"] == f"New Artist {i + 1}"
        assert not (env.root / src).exists()
        # The original is parked in the purge folder, mirroring the path.
        assert (env.purge_dir / src).read_bytes() == env.originals[i]
        # The row follows the file: new path, tag-sourced artist, the
        # version bumped once by the retag and once by the move.
        row = conn.execute(
            "SELECT path, artist, artist_src, row_version, status FROM files WHERE path = ?",
            (dst,),
        ).fetchone()
        assert (
            row["artist"],
            row["artist_src"],
            int(row["row_version"]),
            row["status"],
        ) == (f"New Artist {i + 1}", "tag", 3, "present")
    assert env.draft_row() is None  # the draft was consumed
    job = JobsRepo(conn, lambda: NOW).get(env.job_id)
    assert job is not None and job.state == "succeeded"
    assert job.result is not None
    assert job.result["state"] == "completed"
    assert job.result["stopped_by"] is None


def test_unknown_draft_kind_is_still_rejected(tmp_path: Path) -> None:
    """The kind allow-list is the schema, not the handler: ``'edit'`` is
    admitted by the ``batches`` ``CHECK`` in both the draft and the library
    tables, and an unknown kind is refused by both -- so the handler, which
    copies any kind verbatim, can never run one."""
    state = tmp_path / "state"
    state.mkdir(parents=True)
    db = state / "library.db"
    lib = sqlite3.connect(db)
    lib.row_factory = sqlite3.Row
    migrate(lib, db, state / "backups", NOW)
    draft = web_drafts.open_drafts(state)
    for conn in (draft, lib):
        # 'edit' is admitted by the batches CHECK in both tables ...
        conn.execute(
            "INSERT INTO batches (kind, state, description, request_json, created_at) "
            "VALUES ('edit', 'draft', 'kind test', '{}', ?)",
            (NOW,),
        )
        conn.commit()
        # ...and an unknown kind is still refused.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO batches (kind, state, description, request_json, created_at) "
                "VALUES ('bogus', 'draft', 'kind test', '{}', ?)",
                (NOW,),
            )
    draft.close()
    lib.close()
