"""Tests for the jobs page (P2-12, PLAN §9.2, screen 6).

``GET /jobs`` lists the 50 most recent jobs, newest first, with a progress
bar; ``GET /jobs/{id}`` returns the row fragment alone, polled by htmx every
2 s while the job is not finished. ``POST /jobs/{id}/cancel`` sets the job's
cancel flag (the worker checks it between files); ``POST /jobs/scan``
enqueues a ``scan`` job and ``POST /jobs/hash`` enqueues a ``hash`` job,
each refusing 409 when one of the kind is already queued or running.
``create_app`` registers ``scan_handler`` and ``hash_handler`` on the single
job worker (PLAN §6.4), so an enqueued job really runs. Every POST requires
the per-session CSRF token (P2-10).
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.jobs_repo import JobsRepo
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password
from organize_music.web.csrf import MESSAGE as CSRF_MESSAGE

NOW = "2026-01-01T00:00:00Z"
PASSWORD = "jobs-password"
# base_url makes TestClient send an allowed Host header (PLAN §9.4).
BASE_URL = "http://127.0.0.1:8765"
SILENCE_MP3 = Path(__file__).parent.parent / "fixtures" / "silence.mp3"

# States JobsRepo.finish may move a job to (the rest are set by raw UPDATE).
_FINISH_STATES = ("succeeded", "failed", "cancelled", "paused")


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _app(tmp_path: Path, with_db: bool) -> TestClient:
    """A logged-in TestClient; ``with_db`` migrates library.db first."""
    if with_db:
        db = tmp_path / "library.db"
        conn = open_conn(db)
        migrate(conn, db, tmp_path / "backups", NOW)
        conn.close()
    save_password(tmp_path, PASSWORD)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    client = TestClient(create_app(load_config(None, overrides=overrides)), base_url=BASE_URL)
    client.post("/login", data={"password": PASSWORD})
    return client


def client(tmp_path: Path) -> TestClient:
    """A logged-in TestClient over a migrated state directory."""
    return _app(tmp_path, with_db=True)


def bare_client(tmp_path: Path) -> TestClient:
    """A logged-in TestClient over an empty state directory (no library.db)."""
    return _app(tmp_path, with_db=False)


def token(c: TestClient) -> str:
    """The per-session CSRF token, read from the meta tag base.html renders.

    Rendering any page (even the 503 not-initialised page) issues the token
    into the session, so this works for bare clients too.
    """
    resp = c.get("/jobs")
    match = re.search(r'name="csrf-token" content="([^"]+)"', resp.text)
    assert match is not None, "no csrf-token meta rendered"
    return match.group(1)


def make_job(
    tmp_path: Path,
    kind: str = "scan",
    state: str = "queued",
    done: int = 0,
    total: int | None = None,
    cancel: bool = False,
    error: str | None = None,
) -> int:
    """Insert a job row directly in library.db and return its job_id."""
    conn = open_conn(tmp_path / "library.db")
    try:
        repo = JobsRepo(conn, lambda: NOW)
        job_id = repo.enqueue(kind)
        if state in _FINISH_STATES:
            repo.finish(job_id, state, error=(error, "detail") if error else None)
        elif state != "queued":
            conn.execute("UPDATE jobs SET state = ? WHERE job_id = ?", (state, job_id))
        if done or total is not None:
            repo.progress(job_id, done, total)
        if cancel:
            repo.request_cancel(job_id)
        conn.commit()
        return job_id
    finally:
        conn.close()


def job_row(db: Path, job_id: int) -> sqlite3.Row:
    conn = open_conn(db)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        assert row is not None
        return row
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# GET /jobs
# ---------------------------------------------------------------------------


def test_get_jobs_lists_recent_50_newest_first(tmp_path: Path) -> None:
    c = client(tmp_path)
    ids = [make_job(tmp_path) for _ in range(52)]
    resp = c.get("/jobs")
    assert resp.status_code == 200
    shown = [int(m.group(1)) for m in re.finditer(r'id="job-(\d+)"', resp.text)]
    # 50 most recent, newest first: the two oldest jobs are not shown.
    assert shown == ids[-50:][::-1]


def test_get_jobs_empty_shows_placeholder(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.get("/jobs")
    assert resp.status_code == 200
    assert "No jobs" in resp.text
    # No job rows (the tbody's id="job-list" is not a row).
    assert re.search(r'id="job-\d', resp.text) is None


def test_get_jobs_without_db_is_503(tmp_path: Path) -> None:
    c = bare_client(tmp_path)
    db = tmp_path / "library.db"
    resp = c.get("/jobs")
    assert resp.status_code == 503
    assert not db.exists()  # a read-only request must not create the database


def test_get_jobs_unmigrated_db_is_503(tmp_path: Path) -> None:
    """A present-but-unmigrated database (0-byte file) is a 503, not a 500."""
    c = bare_client(tmp_path)
    (tmp_path / "library.db").write_bytes(b"")
    resp = c.get("/jobs")
    assert resp.status_code == 503
    resp = c.get("/jobs/1")
    assert resp.status_code == 503


def test_page_has_run_scan_button(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.get("/jobs")
    assert resp.status_code == 200
    assert 'hx-post="/jobs/scan"' in resp.text


def test_row_shows_progress_bar(tmp_path: Path) -> None:
    c = client(tmp_path)
    job_id = make_job(tmp_path, state="running", done=40, total=100)
    resp = c.get("/jobs")
    assert resp.status_code == 200
    row = resp.text.split(f'id="job-{job_id}"')[1].split("</tr>")[0]
    assert "width: 40%" in row
    assert "40 / 100" in row


def test_row_shows_error_code_when_failed(tmp_path: Path) -> None:
    c = client(tmp_path)
    job_id = make_job(tmp_path, state="failed", done=3, total=10, error="IO_ERROR")
    resp = c.get("/jobs")
    assert resp.status_code == 200
    row = resp.text.split(f'id="job-{job_id}"')[1].split("</tr>")[0]
    assert "failed" in row
    # The error detail (IO_ERROR) is surfaced next to the state.
    assert "IO_ERROR" in row


# ---------------------------------------------------------------------------
# GET /jobs/{id} (the htmx polled partial)
# ---------------------------------------------------------------------------


def test_get_job_partial_shows_progress(tmp_path: Path) -> None:
    c = client(tmp_path)
    job_id = make_job(tmp_path, state="running", done=40, total=100)
    resp = c.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert f'id="job-{job_id}"' in resp.text
    assert "width: 40%" in resp.text
    assert "40 / 100" in resp.text
    # A not-finished row polls: a load trigger with a 2 s delay, swapping
    # the row itself.
    assert f'hx-get="/jobs/{job_id}"' in resp.text
    assert 'hx-trigger="load delay:2s"' in resp.text
    # A fragment: no page layout.
    assert "<html" not in resp.text
    assert "<table" not in resp.text


def test_get_finished_job_partial_polls_not(tmp_path: Path) -> None:
    c = client(tmp_path)
    job_id = make_job(tmp_path, state="succeeded", done=100, total=100)
    resp = c.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert "succeeded" in resp.text
    assert "hx-trigger" not in resp.text
    assert "hx-get" not in resp.text


def test_get_unknown_job_is_404(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.get("/jobs/9999")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------------------
# POST /jobs/scan
# ---------------------------------------------------------------------------


def test_post_scan_creates_queued_job(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok = token(c)
    resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 202
    job_id = resp.json()["data"]["job_id"]
    row = job_row(tmp_path / "library.db", job_id)
    assert row["kind"] == "scan"
    assert row["state"] == "queued"
    assert row["cancel_requested"] == 0


def test_post_scan_second_is_409(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok = token(c)
    first = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert first.status_code == 202
    second = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "JOB_CONFLICT"


def test_post_scan_refuses_running_scan(tmp_path: Path) -> None:
    c = client(tmp_path)
    make_job(tmp_path, state="running")
    tok = token(c)
    resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "JOB_CONFLICT"


def test_post_scan_refuses_paused_scan(tmp_path: Path) -> None:
    """A paused scan is requeued by the worker and will run again: 409 too."""
    c = client(tmp_path)
    make_job(tmp_path, state="paused")
    tok = token(c)
    resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 409


def test_post_scan_after_finished_scan_is_202(tmp_path: Path) -> None:
    c = client(tmp_path)
    make_job(tmp_path, state="succeeded")
    tok = token(c)
    resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 202


def test_post_scan_without_db_is_503(tmp_path: Path) -> None:
    c = bare_client(tmp_path)
    tok = token(c)  # the 503 page still renders the token meta
    db = tmp_path / "library.db"
    resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 503
    assert not db.exists()  # refusing must not create the database


# ---------------------------------------------------------------------------
# POST /jobs/hash
# ---------------------------------------------------------------------------


def test_post_hash_creates_queued_job(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok = token(c)
    resp = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 202
    job_id = resp.json()["data"]["job_id"]
    row = job_row(tmp_path / "library.db", job_id)
    assert row["kind"] == "hash"
    assert row["state"] == "queued"
    assert row["cancel_requested"] == 0


def test_post_hash_second_is_409(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok = token(c)
    first = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert first.status_code == 202
    second = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "JOB_CONFLICT"


def test_post_hash_refuses_running_hash(tmp_path: Path) -> None:
    c = client(tmp_path)
    make_job(tmp_path, kind="hash", state="running")
    tok = token(c)
    resp = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "JOB_CONFLICT"


def test_post_hash_refuses_paused_hash(tmp_path: Path) -> None:
    """A paused hash is requeued by the worker and will run again: 409 too."""
    c = client(tmp_path)
    make_job(tmp_path, kind="hash", state="paused")
    tok = token(c)
    resp = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 409


def test_post_hash_after_finished_hash_is_202(tmp_path: Path) -> None:
    c = client(tmp_path)
    make_job(tmp_path, kind="hash", state="succeeded")
    tok = token(c)
    resp = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 202


def test_post_hash_without_db_is_503(tmp_path: Path) -> None:
    c = bare_client(tmp_path)
    tok = token(c)  # the 503 page still renders the token meta
    db = tmp_path / "library.db"
    resp = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 503
    assert not db.exists()  # refusing must not create the database


# ---------------------------------------------------------------------------
# POST /jobs/{id}/cancel
# ---------------------------------------------------------------------------


def test_post_cancel_sets_flag(tmp_path: Path) -> None:
    c = client(tmp_path)
    job_id = make_job(tmp_path, state="queued")
    tok = token(c)
    resp = c.post(f"/jobs/{job_id}/cancel", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["job_id"] == job_id
    assert data["state"] == "queued"
    assert data["cancel_requested"] is True
    assert job_row(tmp_path / "library.db", job_id)["cancel_requested"] == 1


def test_post_cancel_unknown_is_404(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok = token(c)
    resp = c.post("/jobs/9999/cancel", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_post_cancel_finished_job_reports_state(tmp_path: Path) -> None:
    """Cancelling a finished job is a no-op: the flag is inert, 200 + state."""
    c = client(tmp_path)
    job_id = make_job(tmp_path, state="failed")
    tok = token(c)
    resp = c.post(f"/jobs/{job_id}/cancel", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 200
    assert resp.json()["data"]["state"] == "failed"
    assert resp.json()["data"]["cancel_requested"] is True


def test_post_cancel_without_db_is_503(tmp_path: Path) -> None:
    c = bare_client(tmp_path)
    tok = token(c)
    resp = c.post("/jobs/1/cancel", headers={"X-CSRF-Token": tok})
    assert resp.status_code == 503
    assert not (tmp_path / "library.db").exists()


# ---------------------------------------------------------------------------
# CSRF (P2-10): every POST requires the per-session token
# ---------------------------------------------------------------------------


def test_post_scan_without_token_is_403(tmp_path: Path) -> None:
    c = client(tmp_path)  # no page rendered yet: the session has no token
    resp = c.post("/jobs/scan")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert resp.json()["error"]["message"] == CSRF_MESSAGE


def test_post_cancel_without_token_is_403(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.post("/jobs/1/cancel")
    assert resp.status_code == 403
    assert resp.json()["error"]["message"] == CSRF_MESSAGE


def test_post_scan_with_wrong_token_is_403(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.post("/jobs/scan", headers={"X-CSRF-Token": "forged-token-value"})
    assert resp.status_code == 403
    assert resp.json()["error"]["message"] == CSRF_MESSAGE


# ---------------------------------------------------------------------------
# Worker wiring: create_app registers the scan handler (P2-12)
# ---------------------------------------------------------------------------


def test_enqueued_scan_runs_via_worker(tmp_path: Path) -> None:
    """The app's lifespan starts the worker, which claims the enqueued scan
    and runs the registered ``scan_handler`` (PLAN §6.4, P2-6)."""
    root = tmp_path / "library"
    track = root / "a" / "one.mp3"
    track.parent.mkdir(parents=True)
    shutil.copyfile(SILENCE_MP3, track)
    state = tmp_path / "state"
    state.mkdir()
    db = state / "library.db"
    conn = open_conn(db)
    migrate(conn, db, state / "backups", NOW)
    conn.close()
    save_password(state, PASSWORD)
    overrides = {"library": root, "library_mount": root, "state_dir": state}
    app = create_app(load_config(None, overrides=overrides))
    with TestClient(app, base_url=BASE_URL) as c:  # lifespan: worker starts
        c.post("/login", data={"password": PASSWORD})
        tok = re.search(r'name="csrf-token" content="([^"]+)"', c.get("/jobs").text).group(1)
        resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
        assert resp.status_code == 202
        job_id = resp.json()["data"]["job_id"]
        # The worker polls every 0.5 s; wait for a terminal state.
        deadline = time.monotonic() + 15
        final: str | None = None
        while time.monotonic() < deadline:
            conn = open_conn(db)
            final = conn.execute("SELECT state FROM jobs WHERE job_id = ?", (job_id,)).fetchone()[0]
            conn.close()
            if final in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.1)
    assert final == "succeeded"


def test_enqueued_hash_runs_via_worker(tmp_path: Path) -> None:
    """The app registers ``hash_handler`` on the single job worker (P3-4):
    a scan seeds the rows, then an enqueued ``hash`` job runs and stamps
    the files' ``audio_hash`` and validity stamp (PLAN C3)."""
    root = tmp_path / "library"
    track = root / "a" / "one.mp3"
    track.parent.mkdir(parents=True)
    shutil.copyfile(SILENCE_MP3, track)
    state = tmp_path / "state"
    state.mkdir()
    db = state / "library.db"
    conn = open_conn(db)
    migrate(conn, db, state / "backups", NOW)
    conn.close()
    save_password(state, PASSWORD)
    overrides = {"library": root, "library_mount": root, "state_dir": state}
    app = create_app(load_config(None, overrides=overrides))

    def wait_terminal(c: TestClient, job_id: int) -> str:
        deadline = time.monotonic() + 15
        final: str | None = None
        while time.monotonic() < deadline:
            conn = open_conn(db)
            final = conn.execute("SELECT state FROM jobs WHERE job_id = ?", (job_id,)).fetchone()[0]
            conn.close()
            if final in ("succeeded", "failed", "cancelled"):
                return final
            time.sleep(0.1)
        return final or "timeout"

    with TestClient(app, base_url=BASE_URL) as c:  # lifespan: worker starts
        c.post("/login", data={"password": PASSWORD})
        tok = re.search(r'name="csrf-token" content="([^"]+)"', c.get("/jobs").text).group(1)
        resp = c.post("/jobs/scan", headers={"X-CSRF-Token": tok})
        assert resp.status_code == 202
        assert wait_terminal(c, resp.json()["data"]["job_id"]) == "succeeded"
        resp = c.post("/jobs/hash", headers={"X-CSRF-Token": tok})
        assert resp.status_code == 202
        final = wait_terminal(c, resp.json()["data"]["job_id"])
        conn = open_conn(db)
        stamped = conn.execute(
            "SELECT audio_hash, hash_kind, hash_size, hash_mtime_ns"
            " FROM files WHERE path = 'a/one.mp3'"
        ).fetchone()
        conn.close()
    assert final == "succeeded"
    assert stamped is not None
    assert stamped["audio_hash"] is not None
    assert stamped["hash_kind"] == "audio"  # the mp3 fixture is a real mp3
    assert stamped["hash_size"] is not None
    assert stamped["hash_mtime_ns"] is not None
