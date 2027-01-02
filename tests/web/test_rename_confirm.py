"""Tests for the rename-by-pattern confirm route (issue organize_music-dnl.14.2).

Part 2 of 4 of the rename-by-pattern pages (PLAN §9.3 screen 3, §6.4,
catalogue P4-6): ``POST /batches/drafts/{draft_id}/confirm`` is the confirm
button on ``preview.html``. It is CSRF-checked by the middleware (PLAN
§9.4), requires ``config.mutations_enabled`` (false answers 403
``MUTATIONS_DISABLED`` and confirms nothing), answers 404 for an unknown
draft, and for a stored draft confirms it: a reservation row in
``library.db`` ``batches`` (kind ``'rename'``, state ``'discarded'``) whose
integer id is what the job carries (``jobs.batch_id`` references
``batches(batch_id)`` and the writer enforces foreign keys — a uuid draft
id cannot go there, no ``draft_id`` column, no migration); the scratch
``batches`` + ``operations`` rows the batch handler
(``ops/batch_handler.py``) reads by that id (one operations row per step of
every ``'ok'``/``'renamed_copy'`` unit; the consumed ``drafts`` row
deleted); and exactly one ``batch`` job enqueued. A scratch-write or
enqueue failure removes what was written (503). The answer is a 303
redirect to the jobs page, where the new job row shows its progress; the
handler adopts the reservation row as the batch when it runs
(organize_music-7wr).
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from organize_music.config import Config, load_config
from organize_music.db import drafts_db, migrate
from organize_music.db.connection import open_writer
from organize_music.db.jobs_repo import JobsRepo
from organize_music.jobs.worker import JobContext
from organize_music.ops.batch_handler import batch_handler
from organize_music.paths import path_key
from organize_music.web import rename_confirm_batch, rename_draft_rows
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
PASSWORD = "confirm-password"
# base_url makes TestClient send an allowed Host header (PLAN §9.4).
BASE_URL = "http://127.0.0.1:8765"


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Env:
    """A migrated ``library.db`` (with the ``jobs`` table), a logged-in web
    client with its session CSRF token, and the scratch ``drafts.db`` path.

    Route-level tests need no library files: the confirm route reads the
    scratch ``drafts`` row and writes the reservation, the scratch rows and
    the job row. The end-to-end test (and ``add_unit``) creates real files
    with ``files`` rows, the way tests/ops/test_batch_handler.py does.
    """

    def __init__(self, tmp_path: Path, mutations_enabled: bool = True) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.root.mkdir()
        self.state.mkdir()
        self.db = self.state / "library.db"
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        conn.close()
        overrides = {
            "library": self.root,
            "library_mount": self.root,
            "state_dir": self.state,
            "work_dir": self.work,
            "purge_dir": self.purge,
            "mutations_enabled": mutations_enabled,
            "library_mount_is_mount_point": False,
        }
        save_password(self.state, PASSWORD)
        self.client = TestClient(
            create_app(load_config(None, overrides=overrides)), base_url=BASE_URL
        )
        # Every route requires a session (organize_music-6tj.12).
        self.client.post("/login", data={"password": PASSWORD})
        # Every mutation requires the per-session CSRF token (P2-10).
        match = re.search(r'name="csrf-token" content="([^"]+)"', self.client.get("/jobs").text)
        assert match is not None, "no csrf-token meta rendered"
        self.token = match.group(1)

    def save_draft(
        self,
        draft_id: str | None = None,
        units: list[dict[str, object]] | None = None,
    ) -> str:
        """Store one draft row in the scratch database, the shape the
        preview saves (``rename_preview_store.save_batch_draft``)."""
        draft_id = draft_id or uuid.uuid4().hex
        units_json = json.dumps(units if units is not None else [])
        dconn = drafts_db.open_drafts(self.state / drafts_db.NAME)
        try:
            dconn.execute(
                "INSERT INTO drafts (draft_id, kind, request_json, units_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    draft_id,
                    "pattern",
                    json.dumps({"template": "{artist}/{album}"}),
                    units_json,
                    NOW,
                ),
            )
            dconn.commit()
        finally:
            dconn.close()
        return draft_id

    def batches(self, batch_id: int) -> sqlite3.Row | None:
        """One ``library.db`` batches row (the reservation, or None)."""
        conn = _open_conn(self.db)
        try:
            return conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        finally:
            conn.close()

    def all_batches(self) -> list[sqlite3.Row]:
        conn = _open_conn(self.db)
        try:
            return list(conn.execute("SELECT * FROM batches ORDER BY batch_id"))
        finally:
            conn.close()

    def scratch_batch(self, batch_id: int) -> sqlite3.Row | None:
        """One scratch ``batches`` row (the confirmed draft, or None)."""
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return dconn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        finally:
            dconn.close()

    def scratch_ops(self, batch_id: int) -> list[sqlite3.Row]:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return list(
                dconn.execute(
                    "SELECT * FROM operations WHERE batch_id = ? ORDER BY unit_seq, step_seq",
                    (batch_id,),
                )
            )
        finally:
            dconn.close()

    def add_unit(self, rel: str, dst: str, content: bytes) -> dict[str, object]:
        """A real file under the library root with a 'present' ``files`` row,
        plus its captured unit (the end-to-end test's fixture; the insert is
        the one tests/ops/test_batch_handler.py uses)."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        st = path.stat()
        conn = _open_conn(self.db)
        try:
            cur = conn.execute(
                "INSERT INTO files "
                "(path, path_key, last_path, status, kind, size, mtime_ns, ext, "
                "artist, artist_src, album_artist, album_artist_src, album, album_src, "
                "title, title_src, track_number, track_number_src, disc_number, "
                "disc_number_src, year, year_src, genre, genre_src, row_version, "
                "first_seen_at, updated_at) "
                "VALUES (?, ?, ?, 'present', 'audio', ?, ?, ?, "
                "'a', 'tag', 'a', 'tag', 'a', 'tag', 't', 'tag', '1', 'tag', '1', 'tag', "
                "'2001', 'tag', 'Rock', 'tag', 1, ?, ?)",
                (rel, path_key(rel), rel, st.st_size, st.st_mtime_ns, "mp3", NOW, NOW),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "file_id": int(cur.lastrowid),
            "status": "ok",
            "current": rel,
            "proposed": dst,
            "message": "",
            "steps": [{"kind": "move", "params": {"src": rel, "dst": dst, "via": None}}],
            "expect_path": rel,
            "size": st.st_size,
            "mtime": st.st_mtime_ns,
            "row_version": 1,
        }

    def config(self) -> Config:
        """A Config over this env's paths (the handler's e2e input)."""
        return load_config(
            None,
            overrides={
                "library": self.root,
                "library_mount": self.root,
                "state_dir": self.state,
                "work_dir": self.work,
                "purge_dir": self.purge,
                "library_mount_is_mount_point": False,
            },
        )

    def draft_row(self, draft_id: str) -> sqlite3.Row | None:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return dconn.execute("SELECT * FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        finally:
            dconn.close()

    def jobs(self) -> list[sqlite3.Row]:
        conn = _open_conn(self.db)
        try:
            return list(conn.execute("SELECT * FROM jobs ORDER BY job_id"))
        finally:
            conn.close()

    def post_confirm(self, draft_id: str, *, with_token: bool = True) -> TestClient.Response:
        data = {"csrf_token": self.token} if with_token else {}
        return self.client.post(
            f"/batches/drafts/{draft_id}/confirm", data=data, follow_redirects=False
        )


# --- the required cases (from the issue) ------------------------------------


def test_confirm_with_mutations_disabled_is_403_and_enqueues_nothing(tmp_path: Path) -> None:
    env = Env(tmp_path, mutations_enabled=False)
    draft_id = env.save_draft()
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 403
    assert "mutations are disabled" in resp.text
    assert env.jobs() == []  # nothing was enqueued
    assert env.draft_row(draft_id) is not None  # and the draft is untouched


def test_confirm_without_valid_csrf_token_is_refused(tmp_path: Path) -> None:
    env = Env(tmp_path)
    draft_id = env.save_draft()
    resp = env.post_confirm(draft_id, with_token=False)
    assert resp.status_code == 403
    assert "CSRF" in resp.text
    assert env.jobs() == []  # the forged request enqueued nothing
    assert env.draft_row(draft_id) is not None


def test_confirm_of_unknown_draft_is_404(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post_confirm(uuid.uuid4().hex)
    assert resp.status_code == 404
    assert env.jobs() == []  # nothing was enqueued


def _unit(
    file_id: int,
    status: str,
    current: str,
    proposed: str | None,
    *,
    size: int = 3,
    mtime: int = 123,
    row_version: int = 1,
    message: str = "",
) -> dict[str, object]:
    """One ``units_json`` entry, the shape
    ``rename_preview_store.save_batch_draft`` stores."""
    steps: list[dict[str, object]] = []
    if status in ("ok", "renamed_copy") and proposed is not None:
        steps = [{"kind": "move", "params": {"src": current, "dst": proposed, "via": None}}]
    return {
        "file_id": file_id,
        "status": status,
        "current": current,
        "proposed": proposed,
        "message": message,
        "steps": steps,
        "expect_path": current,
        "size": size,
        "mtime": mtime,
        "row_version": row_version,
    }


def test_confirm_of_stored_draft_enqueues_batch_job_and_redirects_to_jobs(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    units = [
        _unit(1, "ok", "a/one.mp3", "b/one.mp3"),
        _unit(2, "unchanged", "a/two.mp3", "a/two.mp3"),
        _unit(3, "invalid", "a/three.mp3", None),
        _unit(4, "renamed_copy", "a/four.mp3", "b/four-copy-1.mp3", message="collision"),
    ]
    draft_id = env.save_draft(units=units)
    resp = env.post_confirm(draft_id)
    # 303 redirect to the jobs page (the full page; /jobs/{id} is a
    # polled fragment, not a landing page).
    assert resp.status_code == 303
    assert resp.headers["location"] == "/jobs"
    # Exactly one job was enqueued: a 'batch' job whose batch_id is an
    # integer — the reservation id, not the draft's uuid.
    jobs = env.jobs()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "batch"
    assert jobs[0]["state"] == "queued"
    batch_id = jobs[0]["batch_id"]
    assert isinstance(batch_id, int)
    # The reservation row in library.db the job's foreign key points at
    # (the writer connection runs with PRAGMA foreign_keys=ON, as in
    # production, so it must exist).
    lib = env.batches(batch_id)
    assert lib is not None
    assert (lib["kind"], lib["state"]) == ("rename", "discarded")
    # The uuid drafts row is consumed...
    assert env.draft_row(draft_id) is None
    # ...replaced by the scratch batches row with the same integer id.
    scratch = env.scratch_batch(batch_id)
    assert scratch is not None
    assert (scratch["kind"], scratch["state"]) == ("rename", "draft")
    # ...and its operations: one per step of the 'ok' and 'renamed_copy'
    # units only, numbered by list position (the 'unchanged' unit at
    # position 1 and the 'invalid' unit at position 2 have no rows).
    ops = env.scratch_ops(batch_id)
    assert [
        (op["file_id"], op["unit_seq"], op["step_seq"], op["kind"], op["state"]) for op in ops
    ] == [(1, 0, 0, "move", "planned"), (4, 3, 0, "move", "planned")]
    assert [op["expect_path"] for op in ops] == ["a/one.mp3", "a/four.mp3"]
    # The redirect lands on the jobs page, which shows the new job row.
    page = env.client.get("/jobs")
    assert page.status_code == 200
    assert "batch" in page.text
    assert "queued" in page.text


def test_confirm_of_empty_draft_enqueues_job_and_leaves_no_operations(tmp_path: Path) -> None:
    """A draft with no units still confirms: the reservation and the scratch
    batch row are written, no operations rows, the drafts row is consumed,
    one job enqueued."""
    env = Env(tmp_path)
    draft_id = env.save_draft()
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/jobs"
    batch_id = env.jobs()[0]["batch_id"]
    assert isinstance(batch_id, int)
    assert env.batches(batch_id) is not None
    assert env.scratch_batch(batch_id) is not None
    assert env.scratch_ops(batch_id) == []
    assert env.draft_row(draft_id) is None


def test_failed_enqueue_removes_the_written_rows_and_answers_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 4 (the enqueue) fails: the reservation row and the scratch rows
    are removed, nothing is enqueued, and the answer is 503."""
    env = Env(tmp_path)
    units = [
        _unit(1, "ok", "a/one.mp3", "b/one.mp3"),
        _unit(2, "renamed_copy", "a/two.mp3", "b/two-copy-1.mp3"),
    ]
    draft_id = env.save_draft(units=units)
    seen: list[int] = []

    class BoomRepo:
        def __init__(self, conn: object, clock: object) -> None:
            pass

        def enqueue(self, kind: str, batch_id: int | None = None) -> int:
            assert kind == "batch"
            seen.append(int(batch_id))
            raise sqlite3.IntegrityError("simulated enqueue failure")

    monkeypatch.setattr(rename_confirm_batch, "JobsRepo", BoomRepo)
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 503
    assert env.jobs() == []
    assert len(seen) == 1
    batch_id = seen[0]
    assert env.all_batches() == []  # the reservation row was removed
    assert env.scratch_batch(batch_id) is None  # the scratch rows were removed
    assert env.scratch_ops(batch_id) == []
    assert env.draft_row(draft_id) is None  # consumed in the scratch transaction


def test_failed_scratch_write_removes_the_reservation_and_keeps_the_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 3 (the scratch write) fails: its transaction rolls back (the
    drafts row survives), the reservation row is removed, and the answer is
    503 — the draft can be confirmed again."""
    env = Env(tmp_path)
    units = [_unit(1, "ok", "a/one.mp3", "b/one.mp3")]
    draft_id = env.save_draft(units=units)
    seen: list[int] = []

    def boom(dconn: sqlite3.Connection, **kwargs: object) -> None:
        seen.append(int(kwargs["batch_id"]))
        raise sqlite3.IntegrityError("simulated scratch write failure")

    monkeypatch.setattr(rename_draft_rows, "write_rows", boom)
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 503
    assert env.jobs() == []
    assert len(seen) == 1
    batch_id = seen[0]
    assert env.all_batches() == []  # the reservation row was removed
    assert env.scratch_batch(batch_id) is None  # rolled back
    assert env.draft_row(draft_id) is not None  # the rollback restored it


# --- further behaviour --------------------------------------------------------


def test_confirm_without_database_is_503(tmp_path: Path) -> None:
    """A stored draft but no migrated ``library.db`` (no ``jobs`` table):
    the confirm refuses 503, as the jobs enqueues do, and writes nothing."""
    env = Env(tmp_path)
    draft_id = env.save_draft()
    env.db.unlink()
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 503
    assert env.draft_row(draft_id) is not None  # and the draft is untouched


# --- end to end: the batch handler runs the confirmed job ---------------------


def test_confirm_then_batch_handler_moves_the_file_end_to_end(tmp_path: Path) -> None:
    """The full chain: confirm (reservation, scratch rows, job) and the batch
    handler (P4-4) running that job against a small temp library — the file
    is moved and the job settles, the way tests/ops/test_batch_handler.py
    drives the handler."""
    env = Env(tmp_path)
    unit = env.add_unit("a/one.mp3", "b/one.mp3", b"audio-content-1")
    draft_id = env.save_draft(units=[unit])
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 303
    job_row = env.jobs()[0]
    job_id, batch_id = int(job_row["job_id"]), job_row["batch_id"]
    # Run the handler on the job as the worker would: a fresh writer
    # connection (foreign keys on) over the same library.
    conn = open_writer(env.db)
    try:
        repo = JobsRepo(conn, lambda: NOW)
        job = repo.get(job_id)
        assert job is not None and job.batch_id == batch_id
        result = batch_handler(JobContext(job, conn, repo), env.config())
    finally:
        conn.close()
    assert result.state == "succeeded"
    # The file moved; the source is gone.
    assert (env.root / "b/one.mp3").read_bytes() == b"audio-content-1"
    assert not (env.root / "a/one.mp3").exists()
    # The handler consumed the scratch draft...
    assert env.scratch_batch(batch_id) is None
    assert env.draft_row(draft_id) is None
    # ...and adopted the reservation row as its batch (organize_music-7wr):
    # exactly one batches row, completed, named by the result and the job.
    assert len(env.all_batches()) == 1
    assert env.all_batches()[0]["state"] == "completed"
    assert result.result is not None
    assert result.result["batch_id"] == batch_id
    assert result.result["state"] == "completed"


def test_confirm_leaves_no_discarded_row_after_job_runs(tmp_path: Path) -> None:
    """Confirm, then run the job: no ``'discarded'`` batches row remains
    (the handler adopts the reservation row), and the job's ``batch_id`` is
    the id of the batch that holds the operations (organize_music-7wr)."""
    env = Env(tmp_path)
    unit = env.add_unit("a/one.mp3", "b/one.mp3", b"audio-content-1")
    draft_id = env.save_draft(units=[unit])
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 303
    job_row = env.jobs()[0]
    job_id, batch_id = int(job_row["job_id"]), job_row["batch_id"]
    conn = open_writer(env.db)
    try:
        repo = JobsRepo(conn, lambda: NOW)
        job = repo.get(job_id)
        assert job is not None and job.batch_id == batch_id
        result = batch_handler(JobContext(job, conn, repo), env.config())
    finally:
        conn.close()
    assert result.state == "succeeded"
    conn = _open_conn(env.db)
    try:
        discarded = conn.execute(
            "SELECT count(*) FROM batches WHERE state = 'discarded'"
        ).fetchone()
        ops_ids = conn.execute(
            "SELECT DISTINCT batch_id FROM operations ORDER BY batch_id"
        ).fetchall()
    finally:
        conn.close()
    assert discarded[0] == 0  # no phantom 'discarded' placeholder remains
    assert [row[0] for row in ops_ids] == [batch_id]  # ops under the job's id
    assert result.result is not None and result.result["batch_id"] == batch_id
