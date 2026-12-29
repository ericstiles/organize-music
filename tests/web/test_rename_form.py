"""Tests for the rename-by-pattern form page (issue organize_music-dnl.14.6).

Part 2 of 3 of the rename-by-pattern preview page (organize_music-dnl.14.1,
PLAN §9.3 screen 3): the pattern form and template validation.

* ``GET /batches/rename`` renders the pattern form: a ``template`` input,
  the short vocabulary help list taken from :mod:`naming_vocab`, and a
  hidden ``snapshot_id`` field filled from the query string.
* ``POST /batches/rename/preview`` parses the form (``snapshot_id``,
  ``template``, repeated ``override_<file_id>`` fields), calls
  ``naming_vocab.validate_template`` and, when it raises InvalidTemplate,
  re-renders the form with 422 INVALID_INPUT carrying the message.
* A missing or unreadable ``snapshot_id`` is refused with 422.
* A valid template with a snapshot that stores no rows is refused with 422
  (part 3, organize_music-dnl.14.7, renders the real preview for a stored
  snapshot; see tests/web/test_rename_preview.py).
* The page needs a logged-in session, like the other pages.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.naming_vocab import DEFAULT_TEMPLATE, PLACEHOLDERS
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
    """A real library root with one file, a migrated library.db, a web client.

    Copied from tests/web/test_rename_one.py: the app is built with a
    temp config, a password is saved, the client logs in and then takes
    the per-session CSRF token from the first page render (P2-10).
    """

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.state.mkdir()
        self.db = self.state / "library.db"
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
        # Every route requires a session (organize_music-6tj.12).
        self.client.post("/login", data={"password": TEST_PASSWORD})
        # Every mutation requires the per-session CSRF token (P2-10): the
        # first page render issues it (a real browser has always got a page).
        html = self.client.get("/batches/rename").text
        match = re.search(r'name="csrf-token" content="([^"]+)"', html)
        assert match is not None
        self.token = match.group(1)

    def unlogged(self) -> TestClient:
        """A fresh client on the same app, without a session."""
        return TestClient(self.app, base_url=BASE_URL)

    def post_preview(self, data: dict[str, str]) -> TestClient.Response:
        return self.client.post("/batches/rename/preview", data={"csrf_token": self.token, **data})


def test_rename_form_get_200_shows_the_pattern_input(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get("/batches/rename")
    assert resp.status_code == 200
    assert 'name="template"' in resp.text
    # The form posts to the preview route.
    assert 'action="/batches/rename/preview"' in resp.text


def test_rename_form_get_fills_hidden_snapshot_id_from_the_query(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get("/batches/rename?snapshot_id=42")
    assert resp.status_code == 200
    # The hidden field carries the query string value.
    match = re.search(r'<input\s+type="hidden"\s+name="snapshot_id"\s+value="42"', resp.text)
    assert match is not None
    # Without a query parameter the hidden field is empty (still present).
    plain = env.client.get("/batches/rename")
    assert plain.status_code == 200
    match = re.search(r'<input\s+type="hidden"\s+name="snapshot_id"\s+value=""', plain.text)
    assert match is not None


def test_rename_form_shows_the_vocabulary_help(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get("/batches/rename")
    assert resp.status_code == 200
    for name in sorted(PLACEHOLDERS):
        assert f"${{{name}}}" in resp.text


def test_rename_form_get_requires_login(tmp_path: Path) -> None:
    env = Env(tmp_path)
    client = env.unlogged()
    resp = client.get("/batches/rename", headers={"Accept": "text/html"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    json_resp = client.get("/batches/rename", headers={"Accept": "application/json"})
    assert json_resp.status_code == 401


def test_rename_form_post_requires_login(tmp_path: Path) -> None:
    env = Env(tmp_path)
    client = env.unlogged()
    # For POST the CSRF gate runs before the route's login guard (the session
    # has no token), so an unauthenticated POST is refused with 403, never
    # processed — the same behaviour as the other POST routes (test_csrf).
    resp = client.post(
        "/batches/rename/preview",
        data={"snapshot_id": "1", "template": DEFAULT_TEMPLATE},
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert resp.status_code == 403
    # The HTML error page shows the human message (the machine code
    # INVALID_INPUT travels in the JSON envelope / logs, not the HTML).
    assert "CSRF token missing or wrong" in resp.text


def test_post_invalid_template_is_422_with_the_message(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post_preview({"snapshot_id": "1", "template": "${bogus}"})
    assert resp.status_code == 422
    # The 422 carries the documented plan §8 code and the InvalidTemplate message.
    assert "INVALID_INPUT" in resp.text
    assert "unknown placeholder: ${bogus}" in resp.text
    # The form is re-rendered (the user can fix the template in place).
    assert 'name="template"' in resp.text
    # The typed template and snapshot are kept in the re-rendered form.
    assert "bogus" in resp.text
    assert "1" in resp.text


def test_post_missing_snapshot_id_is_422(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post_preview({"snapshot_id": "", "template": DEFAULT_TEMPLATE})
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    # And a completely absent field is missing too.
    data = {"template": DEFAULT_TEMPLATE, "csrf_token": env.token}
    resp = env.client.post("/batches/rename/preview", data=data)
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_post_unreadable_snapshot_id_is_422(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post_preview({"snapshot_id": "not-a-number", "template": DEFAULT_TEMPLATE})
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_post_valid_template_with_an_empty_snapshot_is_422(tmp_path: Path) -> None:
    # Part 3 (organize_music-dnl.14.7) resolves the snapshot: a stored
    # snapshot id with no rows is refused with 422, not a 501 placeholder.
    env = Env(tmp_path)
    resp = env.post_preview({"snapshot_id": "1", "template": DEFAULT_TEMPLATE})
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    # The form is re-rendered (the user can fix the snapshot in place).
    assert 'name="template"' in resp.text


def test_post_valid_template_with_overrides_and_an_empty_snapshot_is_422(
    tmp_path: Path,
) -> None:
    # Overrides arrive as repeated override_<file_id> fields; parsing them
    # must not break the 422 for a snapshot with no rows (part 3 applies the
    # overrides to a stored snapshot).
    env = Env(tmp_path)
    resp = env.post_preview(
        {
            "snapshot_id": "1",
            "template": DEFAULT_TEMPLATE,
            f"override_{env.file_id}": "01-Artist Album/01-Track.mp3",
        }
    )
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_post_with_a_corrupt_database_is_503_not_initialised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A corrupt library.db answers 503 not-initialised (the same handling as
    routes_rename_one), and the open failure is logged at warning."""
    env = Env(tmp_path)
    env.db.write_bytes(b"not-a-sqlite-database" * 16)
    with caplog.at_level(logging.WARNING, logger="organize_music.web.routes_rename"):
        get = env.client.get("/batches/rename")
        post = env.post_preview({"snapshot_id": "1", "template": DEFAULT_TEMPLATE})
    assert get.status_code == 503
    assert post.status_code == 503
    assert any(
        rec.levelno == logging.WARNING and str(env.db) in rec.getMessage() for rec in caplog.records
    )


def test_post_with_a_missing_database_is_503_not_initialised(tmp_path: Path) -> None:
    """The fresh state: no library.db file at all -> 503 not-initialised."""
    env = Env(tmp_path)
    env.db.unlink()
    for suffix in ("-wal", "-shm"):
        side = Path(str(env.db) + suffix)
        if side.is_file():
            side.unlink()
    assert env.client.get("/batches/rename").status_code == 503
    assert env.post_preview({"snapshot_id": "1", "template": DEFAULT_TEMPLATE}).status_code == 503
