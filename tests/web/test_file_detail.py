"""Tests for the read-only file detail page (P6-4, organize_music-20b).

``GET /files/{file_id}`` renders one file's stored tags with their sources,
its raw tags, status and hash (``templates/file_detail.html``). The page is
read-only (the request opens ``library.db`` read-only and never creates or
changes it), sits behind the same auth guard as the rest of the app, answers
503 for a missing database and 404 for an unknown id.
"""

import json
import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
TEST_PASSWORD = "test-password"
BASE_URL = "http://127.0.0.1:8765"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def record(name: str) -> FileRecord:
    return FileRecord(path=name, size=1024, mtime_ns=1_700, ext="mp3")


def insert_file(conn: sqlite3.Connection, repo: FilesRepo, name: str, **tags: object) -> int:
    """Insert a freshly scanned file, then set the ``tags`` columns on the row."""
    fid = repo.insert_scanned(record(name), "audio", NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def _logged_in(tmp_path: Path) -> TestClient:
    """A TestClient that has logged in (every route requires a session)."""
    save_password(tmp_path, TEST_PASSWORD)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    c = TestClient(create_app(load_config(None, overrides=overrides)), base_url=BASE_URL)
    c.post("/login", data={"password": TEST_PASSWORD})
    return c


def client_with(
    tmp_path: Path, specs: list[tuple[str, dict[str, object]]]
) -> tuple[TestClient, Path, list[int]]:
    """A logged-in client whose library holds the given ``(name, tags)`` rows.

    Returns the client, the database path and the ``file_id`` of each row, in
    the order given.
    """
    db = tmp_path / "library.db"
    conn = open_conn(db)
    migrate(conn, db, tmp_path / "backups", NOW)
    repo = FilesRepo(conn)
    ids = [insert_file(conn, repo, name, **tags) for name, tags in specs]
    repo.commit()
    conn.close()
    return _logged_in(tmp_path), db, ids


def bare_client(tmp_path: Path) -> tuple[TestClient, Path]:
    """A logged-in client over a state_dir with NO library.db."""
    db = tmp_path / "library.db"
    return _logged_in(tmp_path), db


def test_page_shows_tags_with_sources(tmp_path: Path) -> None:
    c, _, ids = client_with(
        tmp_path,
        [
            (
                "x/one.mp3",
                {
                    "artist": "Alpha Band",
                    "artist_src": "tag",
                    "album_artist": "Alpha Band",
                    "album_artist_src": "missing",
                    "album": "Album One",
                    "album_src": "filename",
                    "title": "Song One",
                    "title_src": "folder",
                    "track_number": "3",
                    "track_number_src": "tag",
                    "disc_number": None,
                    "disc_number_src": "missing",
                    "year": "1999",
                    "year_src": "tag",
                    "genre": "Folk",
                    "genre_src": "missing",
                },
            )
        ],
    )
    resp = c.get(f"/files/{ids[0]}")
    assert resp.status_code == 200
    text = resp.text
    # Every one of the eight tag fields with a stored value is shown...
    for value in ("Alpha Band", "Album One", "Song One", "3", "1999", "Folk"):
        assert value in text
    # ...with its provenance source beside it (the Tags table rows).
    assert re.search(r">Alpha Band</td>\s*<td>tag</td>", text)
    assert re.search(r">Album One</td>\s*<td>filename</td>", text)
    assert re.search(r">Song One</td>\s*<td>folder</td>", text)
    assert re.search(r">1999</td>\s*<td>tag</td>", text)


def test_raw_tags_sorted_by_key(tmp_path: Path) -> None:
    c, _, ids = client_with(
        tmp_path,
        [
            ("x/one.mp3", {"raw_tags": json.dumps({"zeta": "1", "alpha": "2", "mid": "3"})}),
            ("x/two.mp3", {}),  # raw_tags stays NULL
        ],
    )
    resp = c.get(f"/files/{ids[0]}")
    assert resp.status_code == 200
    text = resp.text
    # Isolate the raw tags table so page chrome (e.g. the &middot; entity)
    # cannot confuse the ordering check.
    raw = text[text.index("<h3>Raw tags</h3>") :]
    # Every raw tag key is shown...
    for key in ("zeta", "alpha", "mid"):
        assert key in raw
    # ...sorted by key, not in stored (insertion) order.
    assert raw.index("alpha") < raw.index("mid") < raw.index("zeta")
    # NULL raw_tags: the page still renders (200) with an empty state.
    resp2 = c.get(f"/files/{ids[1]}")
    assert resp2.status_code == 200
    assert "no raw tags" in resp2.text.lower()


def test_unknown_id_is_404(tmp_path: Path) -> None:
    c, _, _ = client_with(tmp_path, [("x/one.mp3", {})])
    resp = c.get("/files/999")
    assert resp.status_code == 404
    # The PLAN §8 guard answer (the client prefers JSON with the default
    # Accept: */*): the NOT_FOUND envelope.
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_missing_db_is_503_and_not_created(tmp_path: Path) -> None:
    # A fresh state_dir has no library.db; a read-only request must not
    # create one, and must answer 503 rather than 500.
    c, db = bare_client(tmp_path)
    resp = c.get("/files/1")
    assert resp.status_code == 503
    assert not db.exists(), "GET /files/{file_id} must not create library.db"


def test_get_leaves_database_unchanged(tmp_path: Path) -> None:
    c, db, ids = client_with(
        tmp_path, [("x/one.mp3", {"title": "One", "title_src": "tag", "raw_tags": '{"A": 1}'})]
    )
    before = db.read_bytes()
    resp = c.get(f"/files/{ids[0]}")
    assert resp.status_code == 200
    assert db.read_bytes() == before


def test_values_are_html_escaped(tmp_path: Path) -> None:
    payload = "<script>alert(1)</script>"
    c, _, ids = client_with(tmp_path, [("x/one.mp3", {"title": payload, "title_src": "tag"})])
    resp = c.get(f"/files/{ids[0]}")
    assert resp.status_code == 200
    # Autoescape on: the raw markup never reaches the response...
    assert payload not in resp.text
    # ...but its escaped form does, so the value is still shown.
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text


def test_parked_row_shows_last_path_and_status(tmp_path: Path) -> None:
    c, db, ids = client_with(tmp_path, [("x/parked.mp3", {})])
    # Park the row: status 'gone' with path/path_key NULL (last_path is kept).
    conn = open_conn(db)
    conn.execute(
        "UPDATE files SET path = NULL, path_key = NULL, status = 'gone' WHERE file_id = ?",
        (ids[0],),
    )
    conn.commit()
    conn.close()
    resp = c.get(f"/files/{ids[0]}")
    assert resp.status_code == 200
    assert "x/parked.mp3" in resp.text  # the kept last_path
    assert "gone" in resp.text


def test_files_list_links_each_row_to_detail(tmp_path: Path) -> None:
    c, _, ids = client_with(tmp_path, [("x/one.mp3", {}), ("y/two.mp3", {}), ("z/three.mp3", {})])
    resp = c.get("/files")
    assert resp.status_code == 200
    for file_id in ids:
        assert f'href="/files/{file_id}"' in resp.text


def test_unauthenticated_request_gets_same_response_as_files_list(tmp_path: Path) -> None:
    # A client that has NOT logged in: the detail page must sit behind the
    # same guard as the files list (the same answer).
    c, _, _ = client_with(tmp_path, [("x/one.mp3", {})])
    overrides = {"state_dir": c.app.state.state_dir, "library_mount": c.app.state.library_mount}
    unauth = TestClient(create_app(load_config(None, overrides=overrides)), base_url=BASE_URL)
    # Browser (a text/html Accept): both redirect to /login.
    for path in ("/files", "/files/1"):
        resp = unauth.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"
    # JSON client: both answer the 401 envelope.
    headers = {"Accept": "application/json"}
    a = unauth.get("/files", headers=headers)
    b = unauth.get("/files/1", headers=headers)
    assert a.status_code == 401
    assert b.status_code == 401
    assert a.json() == b.json()
