"""Tests for the rename-by-pattern confirm route (issue organize_music-dnl.14.2).

Part 2 of 4 of the rename-by-pattern pages (PLAN §9.3 screen 3, §6.4,
catalogue P4-6): ``POST /batches/drafts/{draft_id}/confirm`` is the confirm
button on ``preview.html``. It is CSRF-checked by the middleware (PLAN
§9.4), requires ``config.mutations_enabled`` (false answers 403
``MUTATIONS_DISABLED`` and enqueues nothing), answers 404 for an unknown
draft, and for a stored draft enqueues exactly one ``batch`` job whose row
carries the draft id in the ``jobs`` table's ``batch_id`` column — the
batch handler (``ops/batch_handler.py``) reads it back as
``ctx.job.batch_id`` (no ``draft_id`` column, no migration). The answer is
a 303 redirect to the jobs page, where the new job row shows its progress;
the draft row stays in ``drafts.db`` until the handler consumes it.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import drafts_db, migrate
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

    No library files are needed: the confirm route only reads the scratch
    ``drafts`` table and enqueues a job row — the files rows are re-checked
    later by the batch handler (P4-4), which is not under test here.
    """

    def __init__(self, tmp_path: Path, mutations_enabled: bool = True) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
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
            "work_dir": tmp_path / "work",
            "purge_dir": tmp_path / "purge",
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

    def save_draft(self, draft_id: str | None = None) -> str:
        """Store one draft row in the scratch database, the shape the
        preview saves (``rename_preview_store.save_batch_draft``)."""
        draft_id = draft_id or uuid.uuid4().hex
        dconn = drafts_db.open_drafts(self.state / drafts_db.NAME)
        try:
            dconn.execute(
                "INSERT INTO drafts (draft_id, kind, request_json, units_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (draft_id, "pattern", json.dumps({"template": "{artist}/{album}"}), "[]", NOW),
            )
            dconn.commit()
        finally:
            dconn.close()
        return draft_id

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


def test_confirm_of_stored_draft_enqueues_batch_job_and_redirects_to_jobs(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    draft_id = env.save_draft()
    resp = env.post_confirm(draft_id)
    # 303 redirect to the jobs page (the full page; /jobs/{id} is a
    # polled fragment, not a landing page).
    assert resp.status_code == 303
    assert resp.headers["location"] == "/jobs"
    # Exactly one job was enqueued: a 'batch' job whose row carries the
    # draft id in the batch_id column (PLAN §6.4).
    jobs = env.jobs()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "batch"
    assert jobs[0]["state"] == "queued"
    assert jobs[0]["batch_id"] == draft_id
    # The draft row stays in the scratch database: the batch handler
    # (P4-4) consumes it when it runs the job.
    assert env.draft_row(draft_id) is not None
    # The redirect lands on the jobs page, which shows the new job row.
    page = env.client.get("/jobs")
    assert page.status_code == 200
    assert "batch" in page.text
    assert "queued" in page.text


# --- further behaviour --------------------------------------------------------


def test_confirm_without_database_is_503(tmp_path: Path) -> None:
    """A stored draft but no migrated ``library.db`` (no ``jobs`` table):
    the enqueue refuses 503, as the jobs enqueues do."""
    env = Env(tmp_path)
    draft_id = env.save_draft()
    env.db.unlink()
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 503
    assert env.draft_row(draft_id) is not None
