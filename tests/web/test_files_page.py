"""Tests for the files list page (issue b8p.29, P2-11, PLAN §9.2, §9.5).

``create_app`` builds a FastAPI app over library.db: a JSON ``/healthz``, a
redirect from ``/`` to ``/files``, and a paged ``/files`` list (server-side
filters, whitelisted sort, paging, FTS search and a 30 s in-process count
cache over the ``files`` table). Pages are Jinja2-rendered with autoescape
on, so untrusted tag values can never inject markup.
"""

import logging
import re
import sqlite3
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import organize_music.db.files_query as files_query
import organize_music.web.app as web_app
from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.web import files_page
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
TEST_PASSWORD = "test-password"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def record(name: str) -> FileRecord:
    return FileRecord(path=name, size=1024, mtime_ns=1_700, ext="mp3")


def migrated_populated(tmp_path: Path, n: int = 0, titles: dict[int, str] | None = None) -> Path:
    """Create tmp_path/library.db, migrate it, and insert ``n`` rows.

    ``titles`` maps a row index to a title to write into that row so a row's
    ``title`` column carries a real (untrusted) value to render.
    """
    db = tmp_path / "library.db"
    conn = open_conn(db)
    migrate(conn, db, tmp_path / "backups", NOW)
    repo = FilesRepo(conn)
    for i in range(n):
        name = f"artist/album/{i:03d}-Song_{i}.mp3"
        repo.insert_scanned(record(name), "audio", NOW)
    for idx, title in (titles or {}).items():
        row = conn.execute(
            "SELECT file_id FROM files ORDER BY path_key, file_id LIMIT 1 OFFSET ?", (idx,)
        ).fetchone()
        conn.execute("UPDATE files SET title = ? WHERE file_id = ?", (title, row["file_id"]))
    repo.commit()
    conn.close()
    return db


def client(tmp_path: Path, n: int = 0, titles: dict[int, str] | None = None) -> TestClient:
    """A logged-in TestClient over a migrated library.db holding ``n`` rows."""
    migrated_populated(tmp_path, n, titles)
    return _logged_in(tmp_path)


def bare_client(tmp_path: Path) -> tuple[TestClient, Path]:
    """A logged-in TestClient over a state_dir with NO library.db, paired with
    the db path.

    No database is created here, so a read-only ``/files`` request must not
    create one (see organize_music-8gz).
    """
    db = tmp_path / "library.db"
    return _logged_in(tmp_path), db


def _logged_in(tmp_path: Path) -> TestClient:
    """A TestClient that has logged in (every route requires a session).

    The password is stored with ``save_password`` and the session is set by a
    real ``POST /login`` (organize_music-6tj.12: ``require_login`` guards
    every route except ``/login``, ``/healthz`` and ``/static``).
    """
    save_password(tmp_path, TEST_PASSWORD)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    c = TestClient(
        create_app(load_config(None, overrides=overrides)),
        base_url="http://127.0.0.1:8765",
    )
    c.post("/login", data={"password": TEST_PASSWORD})
    return c


@pytest.fixture(autouse=True)
def fresh_count_cache() -> Iterator[None]:
    """Each test starts with an empty in-process count cache (PLAN §9.5)."""
    files_page.clear_count_cache()
    yield
    files_page.clear_count_cache()


def insert_file(conn: sqlite3.Connection, repo: FilesRepo, name: str, **tags: object) -> int:
    """Insert a freshly scanned file, then set the ``tags`` columns on the row."""
    kind = str(tags.pop("kind", "audio"))
    fid = repo.insert_scanned(record(name), kind, NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def client_with(tmp_path: Path, specs: list[tuple[str, dict[str, object]]]) -> TestClient:
    """A logged-in client whose library holds the given ``(name, tags)`` rows."""
    db = tmp_path / "library.db"
    conn = open_conn(db)
    migrate(conn, db, tmp_path / "backups", NOW)
    repo = FilesRepo(conn)
    for name, tags in specs:
        insert_file(conn, repo, name, **tags)
    repo.commit()
    conn.close()
    return _logged_in(tmp_path)


def row_order(text: str) -> list[int]:
    """The ``data-file-id`` values in document order (the rendered row order)."""
    return [int(m) for m in re.findall(r'data-file-id="(\d+)"', text)]


def test_files_missing_db_does_not_create_it(tmp_path: Path) -> None:
    # A fresh state_dir has no library.db; a read-only request must not create
    # one, and must answer 503 rather than 500 with a traceback.
    c, db = bare_client(tmp_path)
    resp = c.get("/files")
    assert resp.status_code == 503
    assert not db.exists(), "GET /files must not create library.db"
    assert "scan" in resp.text.lower()
    assert "500" not in resp.text


def test_files_zero_byte_db_is_503(tmp_path: Path) -> None:
    # A 0-byte library.db (an empty file is a valid empty database) has no
    # ``files`` table, so /files must answer 503, not 500.
    c, db = bare_client(tmp_path)
    db.write_bytes(b"")
    resp = c.get("/files")
    assert resp.status_code == 503
    assert "scan" in resp.text.lower()


def test_healthz_returns_200_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Simulate the drive being mounted at the configured path: a plain tmp dir
    # is not a mount point, so os.path.ismount is patched true for it
    # (issue organize_music-g5v).
    def fake_ismount(path: str | Path) -> bool:
        return str(path) == str(tmp_path)

    monkeypatch.setattr("os.path.ismount", fake_ismount)
    c = client(tmp_path)
    resp = c.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["db"] is True
    assert body["library_mounted"] is True


def test_healthz_reports_db_false_when_library_db_missing(tmp_path: Path) -> None:
    # No library.db was created, so the DB probe must report down, and ok
    # (every component healthy) must be false, not crash.
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    resp = TestClient(app, base_url="http://127.0.0.1:8765").get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["db"] is False


def test_healthz_reports_db_false_for_corrupt_file(tmp_path: Path) -> None:
    # A file at library.db that is not a valid SQLite database reports down.
    (tmp_path / "library.db").write_text("not a database", encoding="utf-8")
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    resp = TestClient(app, base_url="http://127.0.0.1:8765").get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["db"] is False


def test_healthz_ok_false_when_open_reader_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # library.db exists but open_reader raises (unreadable file, I/O error,
    # locked file, bad PRAGMA): the exception must not escape /healthz, which
    # must answer 200 with db: false and ok: false, not 500 (organize_music-8ct).
    (tmp_path / "library.db").write_bytes(b"")

    def _raise(path: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(web_app, "open_reader", _raise)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    resp = TestClient(app, base_url="http://127.0.0.1:8765").get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["db"] is False
    assert body["ok"] is False


def test_healthz_ok_false_for_non_sqlite_bytes(tmp_path: Path) -> None:
    # A file that is not a valid SQLite database (a fixed non-SQLite header):
    # the probe raises sqlite3.DatabaseError, so /healthz answers 200 with
    # db: false and ok: false (organize_music-8ct).
    (tmp_path / "library.db").write_bytes(b"\xde\xad\xbe\xef" * 256)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    resp = TestClient(app, base_url="http://127.0.0.1:8765").get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["db"] is False
    assert body["ok"] is False


def test_healthz_logs_probe_failure_at_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The probe failure must be visible in the server log (with the path)
    # while the JSON body stays {ok, db, library_mounted} with no error
    # details (organize_music-8ct).
    (tmp_path / "library.db").write_bytes(b"")

    def _raise(path: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(web_app, "open_reader", _raise)
    # The drive is mounted (organize_music-g5v): a plain tmp dir is not a mount point.
    monkeypatch.setattr("os.path.ismount", lambda path: str(path) == str(tmp_path))
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    with caplog.at_level(logging.WARNING):
        resp = TestClient(app, base_url="http://127.0.0.1:8765").get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "db": False, "library_mounted": True}
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("library.db" in r.getMessage() for r in warnings)


def test_files_shows_rows(tmp_path: Path) -> None:
    c = client(tmp_path, n=3)
    resp = c.get("/files")
    assert resp.status_code == 200
    text = resp.text
    # Three rows rendered, each with a stable data-file-id attribute.
    assert text.count("data-file-id=") == 3
    assert "artist/album/000-Song_0.mp3" in text


def test_files_page_two_of_150_shows_50(tmp_path: Path) -> None:
    c = client(tmp_path, n=150)
    resp = c.get("/files?page=2")
    assert resp.status_code == 200
    # 150 rows, 100 a page -> page 2 holds the remaining 50.
    assert resp.text.count("data-file-id=") == 50
    # ...and page 1 held the first 100.
    assert c.get("/files?page=1").text.count("data-file-id=") == 100


def test_files_page_zero_and_non_int_are_422(tmp_path: Path) -> None:
    c = client(tmp_path, n=5)
    assert c.get("/files?page=0").status_code == 422
    assert c.get("/files?page=abc").status_code == 422


def test_files_out_of_range_page_redirects_to_last_page(tmp_path: Path) -> None:
    # 150 rows -> 2 pages. page=999 must not render an empty table titled
    # "page 999 of 2" with a Prev link to 998; it must bounce to the real
    # last page (303).
    c = client(tmp_path, n=150)
    resp = c.get("/files?page=999", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/files?page=2"
    # ...and the redirect target renders the (non-empty) last page.
    landed = c.get("/files?page=2")
    assert landed.status_code == 200
    assert landed.text.count("data-file-id=") == 50
    assert "page 2 of 2" in landed.text


def test_files_empty_database_shows_page_one_of_one(tmp_path: Path) -> None:
    # 0 rows: page 1 of 1 with an empty-state message and NO redirect (pages
    # floors at 1, so page=1 is in range and must not loop).
    c = client(tmp_path)
    resp = c.get("/files", follow_redirects=False)
    assert resp.status_code == 200
    assert "page 1 of 1" in resp.text
    assert resp.text.count("data-file-id=") == 0
    assert "no files" in resp.text.lower()


def test_root_redirects_to_files(tmp_path: Path) -> None:
    c = client(tmp_path, n=1)
    resp = c.get("/", follow_redirects=False)
    assert resp.status_code in (301, 302, 307, 308)
    assert resp.headers["location"].startswith("/files")


def test_files_escapes_html_in_tag_values(tmp_path: Path) -> None:
    payload = "<script>alert(1)</script>"
    c = client(tmp_path, n=1, titles={0: payload})
    resp = c.get("/files")
    assert resp.status_code == 200
    # Autoescape on: the raw markup never reaches the response...
    assert payload not in resp.text
    # ...but its escaped form does, so the value is still shown.
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text


def test_files_empty_tag_cells_render_em_dash(tmp_path: Path) -> None:
    # A fresh scan leaves artist/album/title NULL, so empty cells must show an
    # em dash. With autoescape on, writing ``"&mdash;"`` as a fallback escapes
    # it to ``&amp;mdash;`` and the browser shows the literal text ``&mdash;``.
    # The fix must render a real em dash (the character or the entity as markup)
    # and never the double-escaped form.
    c = client(tmp_path, n=1)
    resp = c.get("/files")
    assert resp.status_code == 200
    text = resp.text
    # The double-escaped garbage must never reach the page.
    assert "&amp;mdash;" not in text
    # An em dash must be present, whether as the character or as the entity
    # emitted from outside the escaped expression.
    assert "—" in text or "&mdash;" in text


def test_files_page_and_count_share_one_read_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The rows and the total must come from one read transaction: with two
    # autocommit SELECTs, a scan committing between them makes "N files /
    # page X of Y" disagree with the rows shown. Spy on the connection's
    # ``in_transaction`` flag at the moment each read starts.
    c = client_with(tmp_path, [(f"p/{i:02d}.mp3", {}) for i in range(1, 151)])
    seen: list[bool] = []
    real_query, real_count = files_query.query, files_query.count

    def spy_query(conn: sqlite3.Connection, fq: files_query.FileQuery, offset: int, limit: int):
        seen.append(conn.in_transaction)
        return real_query(conn, fq, offset, limit)

    def spy_count(conn: sqlite3.Connection, fq: files_query.FileQuery) -> int:
        seen.append(conn.in_transaction)
        return real_count(conn, fq)

    monkeypatch.setattr(files_query, "query", spy_query)
    monkeypatch.setattr(files_query, "count", spy_count)
    resp = c.get("/files?page=2")
    assert resp.status_code == 200
    # Both SELECTs must start while a read transaction is open, i.e. they
    # share one snapshot instead of running as two autocommit reads.
    assert seen == [True, True]


# --- P2-11: filters, sort, paging, search (issue organize_music-6tj.16) ---


def test_status_filter_narrows_results(tmp_path: Path) -> None:
    c = client_with(
        tmp_path,
        [
            ("x/one.mp3", {}),
            ("y/three.mp3", {"status": "missing"}),
            ("x/four.mp3", {"status": "changed"}),
        ],
    )
    resp = c.get("/files?status=missing")
    assert resp.status_code == 200
    assert "y/three.mp3" in resp.text
    assert "x/one.mp3" not in resp.text
    assert resp.text.count("data-file-id=") == 1


def test_ext_filter_narrows_results(tmp_path: Path) -> None:
    c = client_with(tmp_path, [("x/one.mp3", {}), ("x/two.flac", {"ext": "flac"})])
    resp = c.get("/files?ext=flac")
    assert resp.status_code == 200
    assert "x/two.flac" in resp.text
    assert "x/one.mp3" not in resp.text


def test_folder_filter_narrows_results(tmp_path: Path) -> None:
    c = client_with(tmp_path, [("x/a.mp3", {}), ("y/b.mp3", {})])
    resp = c.get("/files?folder=x")
    assert resp.status_code == 200
    assert "x/a.mp3" in resp.text
    assert "y/b.mp3" not in resp.text


def test_missing_field_filter_narrows_results(tmp_path: Path) -> None:
    c = client_with(
        tmp_path,
        [
            ("x/one.mp3", {"title": "One", "title_src": "tag"}),
            ("x/two.mp3", {}),  # title_src stays 'missing'
        ],
    )
    resp = c.get("/files?missing_field=title")
    assert resp.status_code == 200
    assert "x/two.mp3" in resp.text
    assert "x/one.mp3" not in resp.text


def test_default_kind_hides_art_files(tmp_path: Path) -> None:
    # files_query defaults to kind='audio' (PLAN §9.2: no kind parameter),
    # so cover art does not appear in the library list.
    c = client_with(tmp_path, [("song.mp3", {}), ("cover.jpg", {"kind": "art", "ext": "jpg"})])
    resp = c.get("/files")
    assert resp.status_code == 200
    assert "song.mp3" in resp.text
    assert "cover.jpg" not in resp.text


def test_search_finds_by_artist(tmp_path: Path) -> None:
    c = client_with(
        tmp_path,
        [
            ("a.mp3", {"artist": "Carbon Leaf", "artist_src": "tag"}),
            ("b.mp3", {"artist": "Aurora", "artist_src": "tag"}),
        ],
    )
    resp = c.get("/files?q=carbon")
    assert resp.status_code == 200
    assert "a.mp3" in resp.text
    assert "b.mp3" not in resp.text


def test_invalid_filter_values_are_422(tmp_path: Path) -> None:
    c = client_with(tmp_path, [("x/one.mp3", {})])
    assert c.get("/files?size=500").status_code == 422
    assert c.get("/files?size=0").status_code == 422
    assert c.get("/files?sort=evil").status_code == 422
    assert c.get("/files?dir=upside").status_code == 422
    assert c.get("/files?status=bogus").status_code == 422
    assert c.get("/files?missing_field=bogus").status_code == 422
    # Boundary values stay valid.
    assert c.get("/files?size=200").status_code == 200
    assert c.get("/files?sort=updated_at&dir=desc").status_code == 200


def test_sort_and_direction_order_rows(tmp_path: Path) -> None:
    c = client_with(
        tmp_path,
        [
            ("a/1.mp3", {"artist": "bravo"}),
            ("a/2.mp3", {"artist": "alpha"}),
            ("a/3.mp3", {"artist": "bravo"}),
        ],
    )
    # Ties break on file_id ascending: "alpha" first, then both "bravo" rows.
    assert row_order(c.get("/files?sort=artist").text) == [2, 1, 3]
    # Descending: the "bravo" rows first (file_id tiebreak), "alpha" last.
    assert row_order(c.get("/files?sort=artist&dir=desc").text) == [1, 3, 2]


def test_sort_by_updated(tmp_path: Path) -> None:
    c = client_with(
        tmp_path,
        [
            ("a/1.mp3", {"updated_at": "2026-03-01T00:00:00Z"}),
            ("a/2.mp3", {"updated_at": "2026-01-01T00:00:00Z"}),
            ("a/3.mp3", {"updated_at": "2026-02-01T00:00:00Z"}),
        ],
    )
    assert row_order(c.get("/files?sort=updated_at").text) == [2, 3, 1]


def test_updated_and_track_columns_render(tmp_path: Path) -> None:
    c = client_with(
        tmp_path, [("a/1.mp3", {"track_number": "3", "updated_at": "2026-06-01T00:00:00Z"})]
    )
    resp = c.get("/files")
    assert resp.status_code == 200
    assert "<td>3</td>" in resp.text
    assert "2026-06-01T00:00:00Z" in resp.text


def test_rows_have_checkboxes_and_select_all_control(tmp_path: Path) -> None:
    c = client_with(tmp_path, [("x/one.mp3", {}), ("y/two.mp3", {})])
    resp = c.get("/files")
    assert resp.status_code == 200
    assert resp.text.count('name="selected"') == 2
    assert 'name="select_all"' in resp.text
    assert "Select all 2 matching" in resp.text


def test_htmx_partial_returns_only_the_table(tmp_path: Path) -> None:
    c = client_with(tmp_path, [("x/one.mp3", {}), ("y/two.mp3", {})])
    resp = c.get("/files", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert "<table" in resp.text
    assert resp.text.count("data-file-id=") == 2
    # No page chrome: the partial is the table fragment alone.
    assert "<!DOCTYPE" not in resp.text
    assert "<html" not in resp.text
    assert "<head>" not in resp.text
    assert "Music Library" not in resp.text


def test_count_is_computed_once_within_30_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client_with(
        tmp_path,
        [("x/one.mp3", {}), ("y/two.mp3", {"status": "missing"}), ("z/three.mp3", {})],
    )
    calls: list[files_query.FileQuery] = []
    real_count = files_query.count

    def spy_count(conn: sqlite3.Connection, fq: files_query.FileQuery) -> int:
        calls.append(fq)
        return real_count(conn, fq)

    monkeypatch.setattr(files_query, "count", spy_count)
    files_page.clear_count_cache()
    c.get("/files")
    c.get("/files")
    assert len(calls) == 1  # the 30 s cache absorbs the second request
    # A different filter is a different cache key.
    c.get("/files?status=missing")
    assert len(calls) == 2


def test_count_cache_expires_after_30_s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with(tmp_path, [("x/one.mp3", {})])
    calls: list[files_query.FileQuery] = []
    real_count = files_query.count

    def spy_count(conn: sqlite3.Connection, fq: files_query.FileQuery) -> int:
        calls.append(fq)
        return real_count(conn, fq)

    clock = [1000.0]
    monkeypatch.setattr(files_page, "_clock", lambda: clock[0])
    monkeypatch.setattr(files_query, "count", spy_count)
    files_page.clear_count_cache()
    c.get("/files")
    clock[0] += 10.0
    c.get("/files")
    assert len(calls) == 1  # still within the 30 s window
    clock[0] += 30.1
    c.get("/files")
    assert len(calls) == 2  # expired: recomputed


def test_out_of_range_redirect_preserves_filters(tmp_path: Path) -> None:
    c = client_with(tmp_path, [("x/one.mp3", {}), ("x/two.mp3", {"status": "missing"})])
    resp = c.get("/files?status=missing&page=9", follow_redirects=False)
    assert resp.status_code == 303
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(resp.headers["location"]).query))
    assert params == {"status": "missing"}
    # ...and the redirect target renders the filtered (non-empty) page.
    landed = c.get("/files?status=missing")
    assert landed.status_code == 200
    assert landed.text.count("data-file-id=") == 1
