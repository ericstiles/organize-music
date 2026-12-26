"""Tests for POST /selections (P4-3, organize_music-dnl.9, PLAN §9.2/§9.5).

The endpoint resolves a selection — the checked row ids, or "select all N
matching" with the current filter — to a server-side snapshot id at preview
time, and answers JSON with the snapshot id and its size. The snapshot rows
live in ``state_dir/drafts.db`` (opened per request by the web process),
never in ``library.db`` (PLAN §6.4: one writer). Invalid requests — both or
neither of ids/select_all, filter values outside the whitelist — are
answered 422 INVALID_INPUT (the snapshot cap is enforced and tested at the
database edge); a not-initialised library is a 503.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.drafts_db import NAME
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
TEST_PASSWORD = "test-password"


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


class Env:
    """A library with five files, a migrated library.db, a logged-in client."""

    def __init__(self, tmp_path: Path, *, create_db: bool = True) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.state.mkdir()
        self.db = self.state / "library.db"
        self.file_ids: list[int] = []
        if create_db:
            self._scan()
        save_password(self.state, TEST_PASSWORD)
        self.app = create_app(
            load_config(
                None,
                overrides={
                    "library": self.root,
                    "library_mount": self.root,
                    "state_dir": self.state,
                    "work_dir": self.work,
                    "purge_dir": self.purge,
                },
            )
        )
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765")
        self.client.post("/login", data={"password": TEST_PASSWORD})
        self.token = self._token()

    def _scan(self) -> None:
        self.root.mkdir(exist_ok=True)
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        repo = FilesRepo(conn)
        files = [
            ("x/01.mp3", {}),
            ("x/02.mp3", {}),
            ("y/03.mp3", {}),
            ("y/04.flac", {"ext": "flac"}),
            ("cover.jpg", {"kind": "art", "ext": "jpg"}),
        ]
        for rel, tags in files:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x00bytes\x00")
            st = path.stat()
            vals: dict[str, object] = {
                "path": rel,
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "ext": tags.get("ext", "mp3"),
            }
            kind = str(tags.pop("kind", "audio"))
            self.file_ids.append(repo.insert_scanned(FileRecord(**vals), kind, NOW))
        conn.commit()
        conn.close()

    def _token(self) -> str:
        """The session's CSRF token (P2-10), issued by any page render.

        A fixed file id: the render (the 404/503 page when the database is
        missing or the row is absent) issues the token into the session.
        """
        html = self.client.get("/files/1/rename").text
        match = re.search(r'name="csrf-token" content="([^"]+)"', html)
        assert match is not None
        return match.group(1)

    # -- request helpers ----------------------------------------------------

    def post(self, payload: dict) -> TestClient.Response:
        return self.client.post("/selections", json=payload, headers={"X-CSRF-Token": self.token})

    def selection_rows(self) -> dict[str, list[int]]:
        """The scratch database's snapshots: snapshot_id -> file_ids."""
        path = self.state / NAME
        if not path.is_file():
            return {}
        conn = _open_conn(path)
        rows = conn.execute("SELECT snapshot_id, file_id FROM selections ORDER BY rowid").fetchall()
        conn.close()
        out: dict[str, list[int]] = {}
        for row in rows:
            out.setdefault(row["snapshot_id"], []).append(int(row["file_id"]))
        return out

    def library_has_scratch_tables(self) -> set[str]:
        conn = _open_conn(self.db)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        conn.close()
        return tables


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_post_selections_from_ids(env: Env) -> None:
    resp = env.post({"ids": [env.file_ids[0], env.file_ids[2]]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["error"] is None
    data = body["data"]
    assert re.fullmatch(r"[0-9a-f]{32}", data["snapshot_id"])
    assert data["count"] == 2
    rows = env.selection_rows()
    assert rows == {data["snapshot_id"]: [env.file_ids[0], env.file_ids[2]]}
    # The snapshot lives in the scratch database, never in library.db.
    assert not ({"selections", "drafts"} & env.library_has_scratch_tables())


def test_post_selections_select_all_with_a_filter(env: Env) -> None:
    resp = env.post({"select_all": True, "ext": "mp3"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["count"] == 3
    rows = env.selection_rows()
    assert len(rows) == 1
    (snap, selected) = next(iter(rows.items()))
    assert set(selected) == set(env.file_ids[0:3])
    assert snap == data["snapshot_id"]


def test_post_selections_select_all_without_a_filter_is_all_audio(env: Env) -> None:
    resp = env.post({"select_all": True})
    assert resp.status_code == 200
    data = resp.json()["data"]
    # The default kind is 'audio': the three mp3s and the flac, not the cover.
    assert data["count"] == 4
    rows = env.selection_rows()
    assert len(rows) == 1
    (snap, selected) = next(iter(rows.items()))
    assert set(selected) == set(env.file_ids[0:4])
    assert snap == data["snapshot_id"]


def test_post_selections_select_all_keeps_the_filter_clauses(env: Env) -> None:
    resp = env.post({"select_all": True, "folder": "x", "q": "01", "status": "present"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    # Only x/01.mp3 matches the folder prefix plus the q token.
    assert data["count"] == 1
    (snap, selected) = next(iter(env.selection_rows().items()))
    assert selected == [env.file_ids[0]]


def test_post_selections_with_both_ids_and_select_all_is_422(env: Env) -> None:
    resp = env.post({"ids": [env.file_ids[0]], "select_all": True})
    assert resp.status_code == 422
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_INPUT"
    assert env.selection_rows() == {}  # nothing stored


def test_post_selections_with_neither_is_422(env: Env) -> None:
    resp = env.post({})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert env.selection_rows() == {}


def test_post_selections_with_an_invalid_status_is_422(env: Env) -> None:
    resp = env.post({"select_all": True, "status": "bogus"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert env.selection_rows() == {}


def test_post_selections_with_an_invalid_missing_field_is_422(env: Env) -> None:
    resp = env.post({"select_all": True, "missing_field": "bogus"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert env.selection_rows() == {}


def test_post_selections_with_non_positive_ids_is_422(env: Env) -> None:
    resp = env.post({"ids": [0]})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert env.selection_rows() == {}


def test_post_selections_without_a_csrf_token_is_403(env: Env) -> None:
    resp = env.client.post("/selections", json={"ids": [env.file_ids[0]]})
    assert resp.status_code == 403


def test_post_selections_without_a_session_is_refused(env: Env) -> None:
    # A fresh client (no session): refused before the route runs. The CSRF
    # middleware (outermost of the two guards) answers 403 for a session
    # without a token; nothing is stored.
    client = TestClient(env.app, base_url="http://127.0.0.1:8765")
    resp = client.post("/selections", json={"ids": [1]})
    assert resp.status_code == 403
    assert env.selection_rows() == {}


def test_select_all_over_the_cap_is_422(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A filter matching more than the snapshot cap is refused, not truncated."""
    from organize_music.web import selections as web_selections

    env = Env(tmp_path)
    monkeypatch.setattr(web_selections, "SNAPSHOT_CAP", 2)
    resp = env.post({"select_all": True, "ext": "mp3"})  # three matches, cap of two
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "INVALID_INPUT"
    assert "cap" in body["error"]["message"]
    assert env.selection_rows() == {}


def test_post_selections_on_a_fresh_library_is_503(tmp_path: Path) -> None:
    env = Env(tmp_path, create_db=False)
    resp = env.post({"select_all": True})
    assert resp.status_code == 503
