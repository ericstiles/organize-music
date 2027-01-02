"""Tests for the edit-field form page (issue organize_music-mau.18).

Slice 1 of 3 of the edit screen (PLAN §9.3 screen 4): ``GET /edit`` renders
the edit form for a selection snapshot.

* ``GET /edit?snapshot_id=`` renders the form: a field ``<select>`` with one
  option per editable field (``ops.plan_edit.EDITABLE``), a value input, and
  an "also re-apply pattern" checkbox checked by default that shows the
  current pattern template. The form posts to ``/batches/edit/preview``
  (the POST route arrives with slice 2, organize_music-mau.19) with a hidden
  ``snapshot_id``.
* An unknown, missing, or unreadable ``snapshot_id`` is refused with 422
  ``INVALID_INPUT`` — the same error page the rename form gives.
* A missing or schema-less database is the 503 "run the scan first" page.
* The page needs a logged-in session, like the other pages.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import drafts_db, migrate, selections
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.naming_vocab import DEFAULT_TEMPLATE
from organize_music.ops.plan_edit import EDITABLE
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
CONTENT = b"\x00track-one-audio-bytes\x00"
REL = "artist/album/001-Song_1.mp3"
TEST_PASSWORD = "test-password"
BASE_URL = "http://127.0.0.1:8765"


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Env:
    """A real library root with one file, a migrated library.db, a snapshot.

    The app is built with a temp config, a password is saved, the client logs
    in, and the one file is stored as a selection snapshot in the scratch
    database (``state_dir/drafts.db``).
    """

    def __init__(self, tmp_path: Path, *, create_db: bool = True) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.state.mkdir()
        self.db = self.state / "library.db"
        self.file_id: int | None = None
        self.snapshot_id: str | None = None
        if create_db:
            self._scan()
        overrides = {
            "library": self.root,
            "library_mount": self.root,
            "state_dir": self.state,
            "work_dir": self.work,
            "purge_dir": self.purge,
            "mutations_enabled": True,
            "library_mount_is_mount_point": False,
        }
        save_password(self.state, TEST_PASSWORD)
        self.app = create_app(load_config(None, overrides=overrides))
        self.client = TestClient(self.app, base_url=BASE_URL)
        self.client.post("/login", data={"password": TEST_PASSWORD})

    def _scan(self) -> None:
        src = self.root / REL
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(CONTENT)
        st = src.stat()
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        self.file_id = FilesRepo(conn).insert_scanned(
            FileRecord(path=Path(REL), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="mp3"),
            "audio",
            NOW,
        )
        conn.commit()
        conn.close()
        dconn = drafts_db.open_drafts(self.state / drafts_db.NAME)
        try:
            self.snapshot_id = selections.create(dconn, NOW, ids=[self.file_id])
        finally:
            dconn.close()

    def unlogged(self) -> TestClient:
        """A fresh client on the same app, without a session."""
        return TestClient(self.app, base_url=BASE_URL)


def test_edit_form_lists_editable_fields(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get(f"/edit?snapshot_id={env.snapshot_id}")
    assert resp.status_code == 200
    # A field <select> with one option per editable field.
    assert 'name="field"' in resp.text
    for name in EDITABLE:
        assert f'<option value="{name}">' in resp.text


def test_edit_form_pattern_checkbox_checked_by_default(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get(f"/edit?snapshot_id={env.snapshot_id}")
    assert resp.status_code == 200
    # The re-apply-pattern checkbox is present and checked by default.
    match = re.search(r'<input[^>]*name="reapply_pattern"[^>]*/?>', resp.text)
    assert match is not None
    assert "checked" in match.group(0)
    # It shows the current pattern template.
    assert DEFAULT_TEMPLATE in resp.text


def test_edit_form_unknown_snapshot_is_error(tmp_path: Path) -> None:
    env = Env(tmp_path)
    # A valid hex id that no snapshot holds is refused with the same 422 the
    # rename form gives for an unknown or missing snapshot.
    resp = env.client.get("/edit?snapshot_id=" + "0" * 32)
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_edit_form_missing_snapshot_is_error(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get("/edit")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_edit_form_unreadable_snapshot_is_error(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get("/edit?snapshot_id=not-hex")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_edit_form_fills_hidden_snapshot_id_from_the_query(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get(f"/edit?snapshot_id={env.snapshot_id}")
    assert resp.status_code == 200
    match = re.search(
        rf'<input\s+type="hidden"\s+name="snapshot_id"\s+value="{env.snapshot_id}"',
        resp.text,
    )
    assert match is not None
    # Without a query parameter the hidden field is empty (still present).
    plain = env.client.get("/edit")
    assert 'name="snapshot_id"' in plain.text


def test_edit_form_posts_to_the_preview_route(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get(f"/edit?snapshot_id={env.snapshot_id}")
    assert resp.status_code == 200
    # The form posts to the preview route (organize_music-mau.19).
    assert 'action="/batches/edit/preview"' in resp.text


def test_edit_form_requires_login(tmp_path: Path) -> None:
    env = Env(tmp_path)
    client = env.unlogged()
    resp = client.get("/edit", headers={"Accept": "text/html"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    json_resp = client.get("/edit", headers={"Accept": "application/json"})
    assert json_resp.status_code == 401


def test_edit_form_with_a_missing_database_is_503(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.db.unlink()
    for suffix in ("-wal", "-shm"):
        side = Path(str(env.db) + suffix)
        if side.is_file():
            side.unlink()
    assert env.client.get(f"/edit?snapshot_id={env.snapshot_id}").status_code == 503


def test_edit_form_with_a_corrupt_database_is_503(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.db.write_bytes(b"not-a-sqlite-database" * 16)
    assert env.client.get(f"/edit?snapshot_id={env.snapshot_id}").status_code == 503
