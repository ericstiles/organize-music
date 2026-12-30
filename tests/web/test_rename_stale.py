"""Tests for the stale-preview message (issue organize_music-dnl.14.3).

Part 3 of 4 of the rename-by-pattern pages (PLAN §9.3 screen 3, §6.4,
catalogue P4-6). When the batch handler fails a job with ``PREVIEW_STALE``
(a ``row_version`` changed after the preview — ``ops/batch_handler.py``),
the job page and the polled row fragment (template ``_job_row.html``) show
'Files changed since preview. Re-preview?' with a link back to the rename
form; nothing was written. A succeeded batch job shows its result counts
and no stale message; a job that failed for another reason shows its error
code and no stale message. The result page (``batch_result.html``, the
rename-one tracer's confirm) shows the same message, a re-preview link and
the 'nothing was written' note when the confirm is refused with
``PREVIEW_STALE``; any other confirm error keeps the generic error div.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.jobs_repo import JobsRepo
from organize_music.models import FileRecord
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
PASSWORD = "stale-password"
CONTENT = b"\x00track-one-audio-bytes\x00"
REL = "artist/album/001-Song_1.mp3"
# base_url makes TestClient send an allowed Host header (PLAN §9.4).
BASE_URL = "http://127.0.0.1:8765"

STALE_MESSAGE = "Files changed since preview."
NOTHING_WRITTEN = "Nothing was written."
RENAME_FORM_LINK = 'href="/batches/rename"'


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


def make_job(
    tmp_path: Path,
    kind: str = "batch",
    state: str = "failed",
    error: str | None = None,
    result: dict[str, object] | None = None,
    done: int = 0,
    total: int | None = None,
) -> int:
    """Insert a finished job row directly in library.db and return its id."""
    conn = open_conn(tmp_path / "library.db")
    try:
        repo = JobsRepo(conn, lambda: NOW)
        job_id = repo.enqueue(kind)
        repo.finish(
            job_id,
            state,
            result=result,
            error=(error, "detail") if error is not None else None,
        )
        if done or total is not None:
            repo.progress(job_id, done, total)
        return job_id
    finally:
        conn.close()


def row_of(page: str, job_id: int) -> str:
    """The <tr> for ``job_id`` out of a full jobs page."""
    return page.split(f'id="job-{job_id}"')[1].split("</tr>")[0]


# ---------------------------------------------------------------------------
# The job page and the polled row fragment (_job_row.html)
# ---------------------------------------------------------------------------


def test_stale_failed_job_shows_message_and_repreview_link(tmp_path: Path) -> None:
    """A batch job failed with PREVIEW_STALE: the row (the polled fragment
    and the full page) shows the plan §8 message, the re-preview link to
    the rename form, and the nothing-was-written note."""
    c = client(tmp_path)
    job_id = make_job(tmp_path, kind="batch", state="failed", error="PREVIEW_STALE")
    # The polled row fragment (GET /jobs/{id}).
    resp = c.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert STALE_MESSAGE in resp.text
    assert RENAME_FORM_LINK in resp.text
    assert NOTHING_WRITTEN in resp.text
    assert "PREVIEW_STALE" in resp.text
    # And the full jobs page renders the same row.
    page = c.get("/jobs")
    assert page.status_code == 200
    row = row_of(page.text, job_id)
    assert STALE_MESSAGE in row
    assert RENAME_FORM_LINK in row
    assert NOTHING_WRITTEN in row


def test_succeeded_job_shows_counts_and_no_stale_message(tmp_path: Path) -> None:
    """A succeeded batch job: the row shows the result counts (succeeded,
    failed, skipped) and no stale message."""
    c = client(tmp_path)
    result = {
        "batch_id": 1,
        "state": "completed",
        "succeeded": 2,
        "failed": 1,
        "skipped": 3,
        "partial": [],
        "stopped_by": None,
        "messages": [],
    }
    job_id = make_job(tmp_path, kind="batch", state="succeeded", result=result)
    resp = c.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert "2 succeeded" in resp.text
    assert "1 failed" in resp.text
    assert "3 skipped" in resp.text
    assert STALE_MESSAGE not in resp.text
    assert RENAME_FORM_LINK not in resp.text


def test_failed_job_with_other_error_does_not_show_stale_message(tmp_path: Path) -> None:
    """A job failed with a code other than PREVIEW_STALE: the error code is
    shown, but no stale message and no re-preview link."""
    c = client(tmp_path)
    job_id = make_job(tmp_path, kind="batch", state="failed", error="IO_ERROR")
    resp = c.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert "IO_ERROR" in resp.text
    assert STALE_MESSAGE not in resp.text
    assert RENAME_FORM_LINK not in resp.text
    assert NOTHING_WRITTEN not in resp.text


# ---------------------------------------------------------------------------
# The result page (batch_result.html, the rename-one tracer's confirm)
# ---------------------------------------------------------------------------


class TracerEnv:
    """A real library root with one file, a migrated library.db, a web
    client (the shape of tests/web/test_rename_one.py's Env, trimmed to
    what the stale result-page test needs)."""

    def __init__(self, tmp_path: Path, mutations_enabled: bool = True) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.db = self.state / "library.db"
        src = self.root / REL
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(CONTENT)
        st = src.stat()
        conn = open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        self.file_id = FilesRepo(conn).insert_scanned(
            FileRecord(path=Path(REL), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="mp3"),
            "audio",
            NOW,
        )
        conn.commit()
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
        self.client.post("/login", data={"password": PASSWORD})
        # The first page render issues the session CSRF token (P2-10).
        match = re.search(
            r'name="csrf-token" content="([^"]+)"',
            self.client.get(f"/files/{self.file_id}/rename").text,
        )
        assert match is not None, "no csrf-token meta rendered"
        self.token = match.group(1)

    def preview(self, new_name: str) -> TestClient.Response:
        data = {"new_name": new_name, "csrf_token": self.token}
        return self.client.post(f"/files/{self.file_id}/rename", data=data)

    def confirm(self) -> TestClient.Response:
        conn = open_conn(self.state / "drafts.db")
        row = conn.execute("SELECT batch_id FROM batches ORDER BY batch_id DESC LIMIT 1")
        batch_id = int(row.fetchone()["batch_id"])
        conn.close()
        return self.client.post(f"/batches/{batch_id}/confirm", data={"csrf_token": self.token})

    def bump_row(self) -> None:
        """Simulate an external change (a scan) between preview and confirm."""
        conn = open_conn(self.db)
        conn.execute(
            "UPDATE files SET size = size + 5, row_version = row_version + 1 WHERE file_id = ?",
            (self.file_id,),
        )
        conn.commit()
        conn.close()


def test_stale_confirm_shows_message_and_repreview_link(tmp_path: Path) -> None:
    """Preview, an external row change, then confirm: the 409 result page
    (batch_result.html) shows the plan §8 message, the re-preview link to
    the file's rename form, and the nothing-was-written note."""
    env = TracerEnv(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    env.bump_row()
    resp = env.confirm()
    assert resp.status_code == 409
    assert STALE_MESSAGE in resp.text
    assert f'href="/files/{env.file_id}/rename"' in resp.text
    assert NOTHING_WRITTEN in resp.text
    assert "PREVIEW_STALE" in resp.text


def test_non_stale_confirm_error_keeps_the_generic_error_div(tmp_path: Path) -> None:
    """A confirm refused for another reason (mutations disabled, 403)
    keeps the generic code+message error div and shows no stale message."""
    env = TracerEnv(tmp_path, mutations_enabled=False)
    assert env.preview("001-Renamed.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 403
    assert "MUTATIONS_DISABLED" in resp.text
    assert "mutations are disabled" in resp.text
    assert STALE_MESSAGE not in resp.text
    assert NOTHING_WRITTEN not in resp.text
